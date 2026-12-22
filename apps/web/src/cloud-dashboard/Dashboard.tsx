import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Cockpit } from './Cockpit';
import type { PitEvent, PitTask, PitProgress } from './pit-types';

const base = '/dashboard/api';
const projectUuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const formatNumber = new Intl.NumberFormat('zh-CN');

const statuses: Record<string, string> = {
  ACTIVE: '进行中', APPROVED: '已批准', AI_REVIEWED: 'AI 已评审', BLOCKED: '阻塞',
  CANCELLED: '已取消', COMPLETED: '已完成', DRAFT: '草稿', EXPIRED: '已过期',
  FAILED: '失败', PENDING: '待处理', REJECTED: '已拒绝', UNVERIFIED: '未验证',
};

type Decision = {
  decision_id: string;
  title: string;
  description?: string;
  reason?: string;
  requested_action?: Record<string, unknown>;
  status: string;
};
type DashboardState = {
  project: { project_id: string; title: string; status: string };
  tasks?: PitTask[];
  progress?: PitProgress;
  kickoff: { title: string; revision: string } | null;
  decisions: Decision[];
  artifacts: { artifact_id: string; name: string; sha256: string; review_status: string; evidence_ids: string[] }[];
  usage: { status: 'OBSERVED' | 'UNAVAILABLE'; input_tokens: number | null; output_tokens: number | null };
};
type ProjectEvent = PitEvent;
type Operation = 'approve' | 'reject';
type AuthChallenge = { ticket: string | null };
const hostActions = {
  subscribe_events: '订阅项目事件', get_handoff: '读取项目交接',
  pause_project: '暂停项目', resume_project: '恢复项目',
} as const;
type HostAction = keyof typeof hostActions;
type HostReview = { action: HostAction; host: 'dsh' | 'codex' };

class RequestError extends Error {
  constructor(readonly status: number) {
    super('Dashboard request failed');
  }
}

function addressProject() {
  const id = new URLSearchParams(window.location.search).get('project');
  return id && projectUuid.test(id) ? id.toLowerCase() : id || null;
}

function addressHostRequest() {
  const values = new URLSearchParams(window.location.search).getAll('host_request');
  if (!values.length) return null;
  return values.length === 1 && projectUuid.test(values[0]) ? values[0].toLowerCase() : '';
}

function pinProject(id: string | null, clearFragment = false) {
  const url = new URL(window.location.href);
  if (id && url.searchParams.get('project') !== id) url.searchParams.set('project', id);
  if (clearFragment) url.hash = '';
  if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url.href);
}

function projectPath(path: string, id: string | null) {
  return id ? `${path}${path.includes('?') ? '&' : '?'}project_id=${encodeURIComponent(id)}` : path;
}

function request(path: string, init: RequestInit = {}) {
  return fetch(`${base}${path}`, { ...init, credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
}

function post(path: string, payload: object, ownerKey: string) {
  return request(path, {
    method: 'POST', referrerPolicy: 'same-origin', body: JSON.stringify(payload),
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${ownerKey}` },
  });
}

export async function exchangeTicket(): Promise<AuthChallenge | null> {
  const ticket = new URLSearchParams(window.location.hash.slice(1)).get('ticket');
  if (ticket === null) return null;
  const candidate = ticket.split('.', 1)[0];
  pinProject(projectUuid.test(candidate) ? candidate.toLowerCase() : null, true);
  if (!ticket) throw new RequestError(401);
  return { ticket };
}

function submitWithOwner(event: FormEvent<HTMLFormElement>, path: string, payload: object) {
  event.preventDefault();
  return postWithOwner(event.currentTarget, path, payload);
}

function postWithOwner(form: HTMLFormElement, path: string, payload: object) {
  const ownerKey = String(new FormData(form).get('owner_key') || '').trim();
  form.reset();
  return ownerKey ? post(path, payload, ownerKey) : Promise.reject(new RequestError(401));
}

function OwnerKey() {
  return <label className="owner-key">所有者密钥<input name="owner_key" type="password" required autoComplete="off" spellCheck={false} /></label>;
}

function Status({ value }: { value: string }) {
  return <span className={`state-label state-${value.toLowerCase()}`}>{statuses[value] || value}</span>;
}

function tokenCount(value: number | null, status: DashboardState['usage']['status']) {
  return status === 'OBSERVED' && value !== null ? formatNumber.format(value) : '—';
}

export function Dashboard({ session }: { session: Promise<AuthChallenge | null> }) {
  const [hostRequest] = useState(addressHostRequest);
  const [data, setData] = useState<DashboardState | null>(null);
  const [failure, setFailure] = useState<'access' | 'network' | null>(null);
  const [challenge, setChallenge] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState('');
  const [connection, setConnection] = useState('正在连接');
  const [events, setEvents] = useState<ProjectEvent[]>([]);
  const displayedProject = useRef<string | null>(null);
  const activeRequest = useRef<{ controller: AbortController; repeat: boolean; promise?: Promise<void> } | undefined>(undefined);

  const showFailure = useCallback((error: unknown) => {
    if (error instanceof RequestError && [401, 403, 404, 409].includes(error.status)) {
      displayedProject.current = null;
      setData(null);
      setEvents([]);
      setFailure('access');
    } else {
      setFailure('network');
    }
  }, []);

  const refresh = useCallback(async () => {
    if (activeRequest.current) {
      activeRequest.current.repeat = true;
      return activeRequest.current.promise;
    }
    const controller = new AbortController();
    const current = { controller, repeat: false, promise: undefined as Promise<void> | undefined };
    activeRequest.current = current;

    async function loadState() {
      do {
        current.repeat = false;
        const expected = addressProject();
        try {
          const response = await request(projectPath('/state', expected), { signal: controller.signal });
          if (controller.signal.aborted) return;
          if (!response.ok) throw new RequestError(response.status);
          const state = await response.json() as DashboardState;
          if (controller.signal.aborted) return;
          if (expected !== addressProject()) {
            current.repeat = true;
            continue;
          }
          const next = state.project.project_id;
          if (expected && next !== expected) throw new RequestError(403);
          pinProject(next);
          if (displayedProject.current !== next) {
            displayedProject.current = next;
            setEvents([]);
          }
          setData(state);
          setFailure(null);
        } catch (error) {
          if (!controller.signal.aborted) showFailure(error);
        }
      } while (current.repeat && !controller.signal.aborted);
    }

    current.promise = loadState().finally(() => {
      if (activeRequest.current === current) activeRequest.current = undefined;
    });
    return current.promise;
  }, [showFailure]);

  useEffect(() => {
    let mounted = true;
    void session.then((pending) => {
      if (!mounted) return;
      if (pending?.ticket) {
        setChallenge(pending.ticket);
        pending.ticket = null;
      } else {
        void refresh();
      }
    }).catch((error: unknown) => { if (mounted) showFailure(error); });
    return () => {
      mounted = false;
      activeRequest.current?.controller.abort();
      activeRequest.current = undefined;
    };
  }, [refresh, session, showFailure]);

  const projectId = data?.project.project_id;
  useEffect(() => {
    if (!projectId) return;
    const currentProject = projectId;
    let source: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;
    const seen = new Set<string>();
    setConnection('正在连接');

    function receive(message: MessageEvent) {
      let update: ProjectEvent;
      try { update = JSON.parse(message.data) as ProjectEvent; } catch { return; }
      if (!update || !Number.isSafeInteger(update.cursor) || update.cursor <= cursor
        || typeof update.event_id !== 'string' || typeof update.event_type !== 'string'
        || typeof update.created_at !== 'string') return;
      cursor = update.cursor;
      if (seen.has(update.event_id)) return;
      seen.add(update.event_id);
      if (seen.size > 100) seen.delete(seen.values().next().value!);
      setEvents((current) => [update, ...current].slice(0, 25));
      refreshTimer ??= setTimeout(() => {
        refreshTimer = undefined;
        void refresh();
      }, 150);
    }

    function connect() {
      const stream = new EventSource(`${base}${projectPath(`/events?after=${cursor}`, currentProject)}`);
      source = stream;
      const isCurrent = () => source === stream && displayedProject.current === currentProject;
      stream.addEventListener('open', () => { if (isCurrent()) setConnection('实时连接'); });
      stream.addEventListener('update', (event) => { if (isCurrent()) receive(event as MessageEvent); });
      stream.addEventListener('error', () => {
        if (!isCurrent()) return;
        stream.close();
        source = undefined;
        setConnection('连接中断，正在重连');
        void refresh();
        retry = setTimeout(connect, 2_000);
      });
    }

    connect();
    return () => {
      source?.close();
      source = undefined;
      clearTimeout(retry);
      clearTimeout(refreshTimer);
    };
  }, [projectId, refresh]);

  async function verifyOwner(event: FormEvent<HTMLFormElement>) {
    if (!challenge) return;
    const pending = submitWithOwner(event, '/exchange', { ticket: challenge });
    setAuthBusy(true);
    setAuthError('');
    try {
      const response = await pending;
      if (response.status === 404 || response.status === 409) {
        setChallenge(null);
        setFailure('access');
        return;
      }
      if (!response.ok) throw new RequestError(response.status);
      setChallenge(null);
      await refresh();
    } catch (error) {
      const denied = error instanceof RequestError && [401, 403].includes(error.status);
      setAuthError(denied ? '验证失败。请核对所有者密钥，或从宿主重新打开工作台。' : '暂时无法验证，请重试。');
    } finally {
      setAuthBusy(false);
    }
  }

  return <>
    {!data && <header className="dash-header"><div className="dash-shell masthead"><span className="service-name"><span className="service-mark" aria-hidden="true" />CEO Agent</span><span>云工作台</span></div></header>}
    <main className={data ? "cockpit-main" : "dash-shell dash-main"}>
      {!data ? <section className="access-panel">
        {challenge ? <><h1>验证所有者身份</h1><p>输入所有者密钥以打开此项目的工作台。</p>
          <form onSubmit={(event) => void verifyOwner(event)}><OwnerKey /><button disabled={authBusy} className="dash-button primary" type="submit">验证并打开工作台</button></form>
          {authError && <p className="error-text" role="alert">{authError}</p>}</>
        : failure === 'access' ? <div role="alert"><h1>需要有效的工作台邀请</h1><p>请从宿主重新打开云工作台。</p></div>
        : failure === 'network' ? <><div role="alert"><h1>暂时无法加载工作台</h1><p>请检查连接后重试。</p></div><button className="dash-button" onClick={() => void refresh()}>重试</button></>
        : <h1 role="status">正在读取工作台…</h1>}
      </section> : <Cockpit key={data.project.project_id} project={data.project} tasks={data.tasks ?? []}
        progress={data.progress ?? { accepted: 0, total: 0, percent: null }} artifacts={data.artifacts}
        events={events} connection={connection} pending={data.decisions.filter(d => d.status === 'PENDING').length}
        notice={<>
          {failure === 'network' && <p className="status-banner" role="alert">暂时无法刷新项目，当前显示上次读取的记录。</p>}
          {hostRequest !== null && <HostRequestPanel key={data.project.project_id} requestId={hostRequest} project={data.project} />}
        </>}>
        <div className="dash-grid">
          <section className="dash-panel kickoff-panel" aria-labelledby="kickoff-heading">
            <h2 id="kickoff-heading">开工报告</h2>
            {data.kickoff ? <div className="report-summary"><div><h3>{data.kickoff.title}</h3><div className="revision">版本 <code>{data.kickoff.revision}</code></div></div><a className="dash-button primary" href={`${base}${projectPath('/report', data.project.project_id)}`} target="_blank" rel="noopener noreferrer">打开开工报告</a></div>
              : <p className="empty-state">尚未生成开工报告</p>}
          </section>

          <DecisionPanel key={data.project.project_id} projectId={data.project.project_id} decisions={data.decisions} refresh={refresh} />

          <section className="dash-panel usage-panel" aria-labelledby="usage-heading">
            <h2 id="usage-heading">用量</h2>
            <dl className="usage-totals"><div><dt>输入 Token</dt><dd>{tokenCount(data.usage.input_tokens, data.usage.status)}</dd></div><div><dt>输出 Token</dt><dd>{tokenCount(data.usage.output_tokens, data.usage.status)}</dd></div></dl>
            {data.usage.status === 'UNAVAILABLE' && <p className="empty-state usage-empty">用量未上报</p>}
          </section>

          <section className="dash-panel artifacts-panel" aria-labelledby="artifacts-heading">
            <h2 id="artifacts-heading">产物与证据</h2>
            {data.artifacts.length ? <ul className="panel-list">{data.artifacts.map((artifact) => <li key={artifact.artifact_id}>
              <div className="record-heading"><h3>{artifact.name}</h3><Status value={artifact.review_status} /></div>
              {artifact.review_status === 'AI_REVIEWED' && <p className="review-note">未经人工抽验</p>}
              <dl className="artifact-facts"><dt>SHA-256</dt><dd><code>{artifact.sha256}</code></dd><dt>证据</dt><dd>{artifact.evidence_ids.length ? artifact.evidence_ids.map((id) => <code key={id}>{id}</code>) : '尚无证据'}</dd></dl>
            </li>)}</ul> : <p className="empty-state">当前没有交付产物</p>}
          </section>
        </div>
      </Cockpit>}
    </main>
  </>;
}

const hostMismatch = '此请求与当前项目不匹配，或所有者会话已失效。请从宿主重新打开工作台。';
const hostExpired = '请求已过期或未知。请从宿主重新发起。';
const hostResolved = { OK: '宿主请求已确认。', DENIED: '宿主请求已拒绝。' } as const;

function HostRequestPanel({ requestId, project }: { requestId: string; project: DashboardState['project'] }) {
  const projectId = project.project_id;
  const [review, setReview] = useState<HostReview | null>(null);
  const [notice, setNotice] = useState<{ message: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const path = `/host/requests/${encodeURIComponent(requestId)}`;
  const isBound = useCallback(() => addressProject() === projectId && addressHostRequest() === requestId,
    [projectId, requestId]);

  useEffect(() => {
    if (!requestId || !projectUuid.test(projectId) || !isBound()) {
      setNotice({ message: requestId ? hostMismatch : '宿主请求号无效。请从宿主重新打开工作台。', error: true });
      return;
    }
    const controller = new AbortController();
    async function load() {
      try {
        const response = await request(projectPath(path, projectId), { signal: controller.signal });
        if (!response.ok) throw new RequestError(response.status);
        const value = await response.json() as Partial<HostReview & { request_id: string; project_id: string; status: string }> | null;
        if (controller.signal.aborted) return;
        if (!isBound() || value?.project_id !== projectId || value.request_id !== requestId) {
          setNotice({ message: hostMismatch, error: true });
        } else if (value.status === 'OK' || value.status === 'DENIED') {
          setNotice({ message: hostResolved[value.status], error: false });
        } else if (value.status === 'EXPIRED_OR_UNKNOWN') {
          setNotice({ message: hostExpired, error: true });
        } else if (value.status === 'AWAITING_OWNER' && (value.host === 'dsh' || value.host === 'codex')
          && value.action && Object.hasOwn(hostActions, value.action)) {
          setReview({ host: value.host, action: value.action });
        } else {
          setNotice({ message: '无法核对宿主请求的动作和范围。请从宿主重新打开工作台。', error: true });
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        const status = error instanceof RequestError ? error.status : 0;
        setNotice({ message: [401, 403, 409].includes(status) ? hostMismatch
          : [404, 410].includes(status) ? hostExpired : '暂时无法读取宿主请求。请检查连接后从宿主重新打开工作台。', error: true });
      }
    }
    void load();
    return () => controller.abort();
  }, [isBound, path, projectId, requestId]);

  async function resolve(form: HTMLFormElement | null, operation: 'confirm' | 'deny') {
    if (!form || !review || submitting.current) return;
    if (!isBound()) {
      form.reset();
      setReview(null);
      setNotice({ message: hostMismatch, error: true });
      return;
    }
    submitting.current = true;
    setBusy(true);
    setNotice(null);
    try {
      const response = await postWithOwner(form, projectPath(`${path}/${operation}`, projectId), {});
      if (!response.ok) throw new RequestError(response.status);
      const outcome = (await response.json() as { status?: unknown } | null)?.status;
      if (outcome === 'EXPIRED_OR_UNKNOWN') throw new RequestError(410);
      if (outcome !== 'OK' && outcome !== 'DENIED') throw new RequestError(0);
      setReview(null);
      setNotice({ message: hostResolved[outcome], error: false });
      if (isBound()) {
        const url = new URL(window.location.href);
        url.searchParams.delete('host_request');
        window.history.replaceState(window.history.state, '', url.href);
      }
    } catch (error) {
      const status = error instanceof RequestError ? error.status : 0;
      if (status !== 401) setReview(null);
      setNotice({ error: true, message: status === 401 ? '所有者验证失败。请核对所有者密钥后再确认。'
        : status === 403 ? hostMismatch : [404, 410].includes(status) ? hostExpired
        : '无法确认请求是否已处理。请从宿主检查结果。' });
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const action = review && hostActions[review.action];
  const read = review?.action === 'subscribe_events' || review?.action === 'get_handoff';
  return <section className="dash-panel host-request-panel" aria-labelledby="host-request-heading">
    <h2 id="host-request-heading">宿主请求确认</h2>
    <div className="host-request-content">
      {notice && <p className={notice.error ? 'error-text' : ''} role={notice.error ? 'alert' : 'status'}>{notice.message}</p>}
      {!review && !notice && <p role="status">正在核对宿主请求…</p>}
      {review && <>
        <dl className="host-request-facts">
          <dt>项目</dt><dd>{project.title}</dd>
          <dt>项目 ID</dt><dd><code>{projectId}</code></dd>
          <dt>请求方自报</dt><dd>{review.host === 'dsh' ? 'DSH' : 'Codex'}</dd>
          <dt>动作</dt><dd>{action}</dd>
          <dt>核对码</dt><dd><code>{requestId.slice(0, 8)}</code></dd>
        </dl>
        <p className="host-request-scope">确认前，请回到你刚发起请求的原会话，核对 8 位码、项目和动作。</p>
        <p className="host-request-scope">{read ? '该宿主仅可读取此项目的事件和交接，最长 15 分钟。'
          : `仅确认本次${action}。每次暂停或恢复都需单独确认。`}</p>
        <form className="host-request-form" onSubmit={(event) => event.preventDefault()}>
          <OwnerKey />
          <div className="action-row">
            <button className="dash-button primary" type="button" disabled={busy} onClick={(event) => void resolve(event.currentTarget.form, 'confirm')}>
              {read ? '确认读权限' : `确认${action}`}
            </button>
            <button className="dash-button danger" type="button" disabled={busy} onClick={(event) => void resolve(event.currentTarget.form, 'deny')}>拒绝请求</button>
            {busy && <span className="host-request-scope" role="status">正在提交…</span>}
          </div>
        </form>
      </>}
    </div>
  </section>;
}

function DecisionPanel({ projectId, decisions, refresh }: { projectId: string; decisions: Decision[]; refresh: () => Promise<void> }) {
  const [selection, setSelection] = useState<{ decision: Decision; operation: Operation; payload: object } | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ message: string; error: boolean } | null>(null);

  function selectDecision(decision: Decision, operation: Operation) {
    if (operation === 'approve' && !decision.requested_action) return;
    const payload = operation === 'approve' ? { requested_action: decision.requested_action } : {};
    setResult(null);
    setSelection({ decision, operation, payload });
  }

  async function resolveDecision(event: FormEvent<HTMLFormElement>, selected: NonNullable<typeof selection>) {
    const { decision, operation, payload } = selected;
    const path = projectPath(`/decisions/${encodeURIComponent(decision.decision_id)}/${operation}`, projectId);
    const pending = submitWithOwner(event, path, payload);
    setBusy(true);
    setResult(null);
    try {
      const response = await pending;
      if (!response.ok) throw new RequestError(response.status);
      setSelection(null);
      setResult({ message: '决策已提交', error: false });
      await refresh();
    } catch (error) {
      const status = error instanceof RequestError ? error.status : 0;
      if (status === 409) setSelection(null);
      const message = status === 409 ? '决策状态已变更，请检查最新记录。'
        : [401, 403].includes(status) ? '所有者验证失败或会话已失效。' : '未能确认决策结果，请检查最新记录。';
      setResult({ message, error: true });
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  const pendingCount = decisions.filter((item) => item.status === 'PENDING').length;
  return <section className="dash-panel decisions-panel" aria-labelledby="decisions-heading">
    <div className="section-heading"><h2 id="decisions-heading">待决策</h2>{pendingCount > 0 && <span className="pending-count">{pendingCount} 项待处理</span>}</div>
    {result && <p className={`decision-result ${result.error ? 'error-text' : ''}`} role={result.error ? 'alert' : 'status'}>{result.message}</p>}
    {decisions.length ? <ul className="panel-list">{decisions.map((decision) => {
      const selected = decision.status === 'PENDING' && selection?.decision.decision_id === decision.decision_id ? selection : null;
      const item = selected?.decision ?? decision;
      const approving = selected?.operation === 'approve';
      const label = approving ? '批准' : '拒绝';
      return <li key={item.decision_id}>
        <div className="record-heading"><h3>{item.title}</h3><Status value={item.status} /></div>
        {item.reason && <p className="decision-reason">{item.reason}</p>}
        {item.description && item.description !== item.reason && <p className="decision-reason">{item.description}</p>}
        {item.requested_action && <details className="decision-details" open={approving}><summary>查看请求参数</summary><pre>{JSON.stringify(item.requested_action, null, 2)}</pre></details>}
        {item.status === 'PENDING' && (selected ? <form className="decision-form" onSubmit={(event) => void resolveDecision(event, selected)}>
          <p>确认{label}「{item.title}」</p><OwnerKey /><div className="action-row"><button type="submit" disabled={busy} className={`dash-button ${approving ? 'primary' : 'danger'}`}>确认{label}</button><button type="button" disabled={busy} className="dash-button" onClick={() => setSelection(null)}>取消</button></div>
        </form> : <div className="action-row"><button className="dash-button" disabled={busy || !item.requested_action} onClick={() => selectDecision(item, 'approve')}>批准</button><button className="dash-button danger" disabled={busy} onClick={() => selectDecision(item, 'reject')}>拒绝</button></div>)}
      </li>;
    })}</ul> : <p className="empty-state">当前没有待决策</p>}
  </section>;
}
