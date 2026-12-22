import { type FormEvent, useEffect, useState } from 'react';
import { api, ApiError, errorMessage } from './api';
import './MobileTaskPage.css';

type Confirmation = { receipt_id: string; confirmed_at: string; task_id: string; etag: string };
type TaskView = {
  task: { task_id: string; title: string; description: string; status: string };
  etag: string;
  confirmation: Confirmation | null;
  report_available?: boolean;
};
type CloudReport = {
  data_cutoff: string; sha256: string; tasks: number; trusted_deliveries: number;
  in_progress: number; blocked: number; pending_decisions: number; review_note: string;
};
const storageKey = 'ceo-agent-mobile-token';
const base = '/api/mobile';

export default function MobileTaskPage() {
  const [initialSession] = useState(() => {
    try { return { token: sessionStorage.getItem(storageKey) || '', error: '' }; }
    catch { return { token: '', error: '浏览器禁止了会话存储，请允许此网站保存会话后重新加载。' }; }
  });
  const [token, setToken] = useState(initialSession.token);
  const [code, setCode] = useState('');
  const [view, setView] = useState<TaskView | null>(null);
  const [report, setReport] = useState<CloudReport | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [command, setCommand] = useState('');

  function resetPairing() {
    sessionStorage.removeItem(storageKey);
    setToken('');
    setView(null);
    setReport(null);
    setError('');
  }

  function showFailure(cause: unknown) {
    if (cause instanceof ApiError && cause.status === 401) resetPairing();
    setError(errorMessage(cause));
  }

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    setView(null);
    api<TaskView>(base + '/task', { signal: controller.signal, headers: { 'X-Device-Token': token } })
      .then(result => {
        if (!controller.signal.aborted) {
          setView(result);
          setCommand(crypto.randomUUID());
        }
      }).catch((cause: unknown) => { if (!controller.signal.aborted) showFailure(cause); });
    return () => controller.abort();
  }, [token, refresh]);

  async function pair(event: FormEvent) {
    event.preventDefault();
    if (busy || !code.trim()) return;
    setBusy(true);
    setError('');
    try {
      const device = await api<{ token: string }>(base + '/pair', {
        method: 'POST', headers: { 'X-Device-Token': '' }, body: JSON.stringify({ code: code.trim() }),
      });
      sessionStorage.setItem(storageKey, device.token);
      setCode('');
      setToken(device.token);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 401 ? '配对码已失效，请获取新的配对码。' : errorMessage(cause));
    } finally { setBusy(false); }
  }

  async function confirm() {
    if (!view || !command || busy) return;
    setBusy(true);
    setError('');
    try {
      const receipt = await api<Confirmation>(base + '/task/confirm', {
        method: 'POST', headers: { 'X-Device-Token': token, 'If-Match': view.etag, 'Idempotency-Key': command },
      });
      setView({ ...view, confirmation: receipt });
    } catch (cause) {
      showFailure(cause);
      if (cause instanceof ApiError && (cause.status === 409 || cause.status === 412)) {
        setRefresh(x => x + 1);
      }
    } finally { setBusy(false); }
  }

  async function readReport() {
    if (busy || !view?.report_available) return;
    setBusy(true);
    setError('');
    try {
      setReport(await api<CloudReport>(base + '/task/report', { headers: { 'X-Device-Token': token } }));
    } catch (cause) { showFailure(cause); }
    finally { setBusy(false); }
  }

  return <main className="mobile-task">
    <header><span>CEO Agent</span><strong>手机任务</strong></header>
    {error && <p role="alert">{error}</p>}
    {initialSession.error ? <p role="alert">{initialSession.error} <a href="/mobile">重新加载</a></p> : !token ? <form onSubmit={pair}>
      <h1>配对手机</h1><p>输入这项任务的单次配对码。</p>
      <label htmlFor="mobile-code">配对码</label>
      <input id="mobile-code" type="password" autoComplete="off" autoCapitalize="none" spellCheck={false}
        value={code} maxLength={22} onChange={e => setCode(e.target.value)} />
      <button disabled={busy || !code.trim()}>{busy ? '正在配对…' : '配对此设备'}</button>
    </form> : view ? <section>
      <p>任务状态 · {view.task.status}</p>
      <h1>{view.task.title}</h1><p className="mobile-description">{view.task.description}</p>
      {view.confirmation ? <div role="status">
        <h2>已确认阅读</h2>
        <dl><dt>确认时间</dt><dd><time dateTime={view.confirmation.confirmed_at}>{new Date(view.confirmation.confirmed_at).toLocaleString('zh-CN')}</time></dd>
        <dt>回执编号</dt><dd>{view.confirmation.receipt_id}</dd></dl>
      </div> : <button type="button" disabled={busy || !command} onClick={confirm}>{busy ? '正在确认…' : '确认已阅'}</button>}
      {view.report_available && (report ? <article aria-label="云端简报">
        <h2>云端简报</h2>
        <p>截至 <time dateTime={report.data_cutoff}>{new Date(report.data_cutoff).toLocaleString('zh-CN')}</time></p>
        <dl className="mobile-report-metrics">
          <dt>任务总数</dt><dd>{report.tasks}</dd><dt>已完成交付</dt><dd>{report.trusted_deliveries}</dd>
          <dt>进行中</dt><dd>{report.in_progress}</dd><dt>受阻或待核验</dt><dd>{report.blocked}</dd>
          <dt>待决策</dt><dd>{report.pending_decisions}</dd>
        </dl>
        <p>{report.review_note}</p>
        <details><summary>核对报告</summary><p>SHA-256</p><code>{report.sha256}</code></details>
      </article> : <button type="button" disabled={busy} onClick={readReport}>查看云端简报</button>)}
      <button type="button" className="mobile-pair-again" disabled={busy} onClick={resetPairing}>重新配对</button>
    </section> : error ? <button type="button" onClick={() => { setError(''); setRefresh(x => x + 1); }}>重新读取任务</button>
      : <p role="status">正在读取任务…</p>}
  </main>;
}
