import { useCallback, useEffect, useRef, useState } from 'react';
import { PersonalApiError, personalFetch } from './fetch';
import { assetTitle } from '../recordLabels';
import type { Briefing, Item, Memory, Message, Thread } from './types';
import './personal.css';

const routeLabels: Record<string, string> = { direct_answer: '直接回复', memory_query: '记忆查询', tool_call: '只读工具', schedule: '定时跟进', project: '项目规划', decision: '待决策' };
const statusLabels = new Map(Object.entries({
  DRAFT: '草稿', OPEN: '待处理', ACTIVE: '进行中', PENDING: '待处理', READY: '可开始',
  BLOCKED: '受阻', RUNNING: '正在执行', DONE: '已完成', COMPLETED: '已完成', SUBMITTED: '待复核',
  UNVERIFIED: '未验证', REJECTED: '已拒绝', FAILED: '失败', VERIFIED: '已核验',
  CANCELLED: '已取消', PAUSED: '已暂停', SUSPENDED: '已暂停', APPROVED: '已批准',
}));
const statusText = (value: unknown) => typeof value === 'string' ? statusLabels.get(value) ?? '状态待确认' : '';
const makeKey = () => crypto.randomUUID();

function hostId() {
  const stored = localStorage.getItem('ceo-personal-browser');
  if (stored) return stored;
  const id = `browser-${makeKey()}`;
  localStorage.setItem('ceo-personal-browser', id);
  return id;
}

export function PersonalAgentPage() {
  const [session, setSession] = useState('');
  const [threads, setThreads] = useState<Thread[]>([]);
  const [thread, setThread] = useState('');
  const [messages, setMessages] = useState<Message[]>([]);
  const [provider, setProvider] = useState('');
  const [connection, setConnection] = useState('正在连接');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState('');
  const [tab, setTab] = useState<'memory' | 'briefing'>('briefing');
  const [memories, setMemories] = useState<Memory[]>([]);
  const [query, setQuery] = useState('');
  const [briefing, setBriefing] = useState<Briefing | null>(null);
  const [correction, setCorrection] = useState<Memory | null>(null);
  const [statement, setStatement] = useState('');
  const [profile, setProfile] = useState<{ timezone: string; proactive_mode: string } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const pending = useRef<{ content: string; key: string; thread: string } | null>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const historySequence = useRef(0);

  const loadHistory = useCallback(async (tid: string) => {
    const sequence = ++historySequence.current;
    const data = await personalFetch<{ messages: Message[] }>(`/threads/${encodeURIComponent(tid)}`);
    if (sequence === historySequence.current) setMessages(data.messages);
  }, []);

  useEffect(() => {
    let active = true;
    setConnection('正在连接'); setError('');
    void (async () => {
      try {
        const [status, settings, summary] = await Promise.all([
          personalFetch<{ provider_status: string }>('/status'),
          personalFetch<{ timezone: string; proactive_mode: string }>('/profile'),
          personalFetch<Briefing>('/briefing'),
        ]);
        let existing = localStorage.getItem('ceo-personal-session') || '';
        let items: Thread[] = [];
        if (existing) {
          try {
            const result = await personalFetch<{ items: Thread[] }>(`/threads?session_id=${encodeURIComponent(existing)}`);
            items = result.items.filter(t => t.session_id === existing);
          } catch (e) {
            if (!(e instanceof PersonalApiError) || e.status !== 404) throw e;
            if (active && localStorage.getItem('ceo-personal-session') === existing) {
              localStorage.removeItem('ceo-personal-session');
              localStorage.removeItem('ceo-personal-thread');
              ++historySequence.current;
              setMessages([]);
            }
            existing = '';
          }
        }
        if (!active) return;
        const selected = items.find(t => t.thread_id === localStorage.getItem('ceo-personal-thread')) ?? items.at(-1);
        setSession(existing); setThreads(items); setThread(selected?.thread_id || ''); setProfile(settings); setBriefing(summary);
        setProvider(status.provider_status); setConnection('已连接');
      } catch (e) { if (active) { setError(e instanceof Error ? e.message : '连接失败'); setConnection('连接中断'); } }
    })();
    return () => { active = false; };
  }, [refresh]);

  useEffect(() => {
    if (!thread) return;
    localStorage.setItem('ceo-personal-thread', thread);
    setMessages([]); setNotice('');
    void loadHistory(thread).catch(() => setError('历史读取失败，请重新连接。'));
  }, [thread, loadHistory]);

  const loadMemories = useCallback(async () => {
    const data = await personalFetch<{ items: Memory[] }>(`/memories?query=${encodeURIComponent(query)}`);
    setMemories(data.items);
  }, [query]);

  useEffect(() => {
    if (tab === 'memory' && connection === '已连接') void loadMemories().catch(() => setError('记忆读取失败，请重试。'));
  }, [tab, connection, loadMemories]);

  const connected = connection === '已连接';

  async function prepare(create = false) {
    let sid = session;
    if (!sid) {
      const mapped = await personalFetch<{ session_id: string }>('/sessions', 'POST', { harness: 'web', provider_session_id: hostId() });
      sid = mapped.session_id;
      setSession(sid);
      localStorage.setItem('ceo-personal-session', sid);
      const list = await personalFetch<{ items: Thread[] }>(`/threads?session_id=${encodeURIComponent(sid)}`);
      setThreads(list.items);
      const existing = list.items.find(t => t.thread_id === localStorage.getItem('ceo-personal-thread')) ?? list.items.at(-1);
      if (!create && existing) {
        setThread(existing.thread_id);
        return { sid, tid: existing.thread_id };
      }
    }
    if (!create && thread) return { sid, tid: thread };
    const created = await personalFetch<Thread>('/threads', 'POST', { session_id: sid, title: '新对话' });
    setThreads(old => [...old, created]); setThread(created.thread_id);
    return { sid, tid: created.thread_id };
  }

  async function send() {
    if (!connected || busy || !draft.trim()) return;
    const content = draft.trim();
    setBusy(true); setError(''); setNotice('');
    try {
      const { sid, tid } = await prepare();
      if (!pending.current || pending.current.content !== content || pending.current.thread !== tid)
        pending.current = { content, key: makeKey(), thread: tid };
      await personalFetch('/messages', 'POST', { session_id: sid, thread_id: tid, content, dedupe_key: pending.current.key });
      pending.current = null; setDraft('');
      await loadHistory(tid);
      setBriefing(await personalFetch<Briefing>('/briefing'));
    } catch (e) {
      if (e instanceof PersonalApiError && e.status === 503 && e.detail.status === 'UNCONFIGURED') {
        const tid = pending.current?.thread;
        pending.current = null; setDraft('');
        if (tid) await loadHistory(tid);
        setNotice('消息已保存。网页还不能回复，请在 Codex 或 DeepSeek Harness 里继续。');
      } else setError(e instanceof Error ? e.message : '消息发送失败，请重试。');
    } finally { setBusy(false); textarea.current?.focus(); }
  }

  async function newThread() {
    if (!connected || busy) return;
    setBusy(true); setError('');
    try {
      await prepare(true); setDraft(''); pending.current = null;
    } catch (e) { setError(e instanceof Error ? e.message : '创建失败'); }
    finally { setBusy(false); }
  }

  async function saveCorrection() {
    if (!correction || !statement.trim() || busy) return;
    setBusy(true); setError('');
    try {
      const { sid, tid } = await prepare();
      await personalFetch(`/memories/${encodeURIComponent(correction.memory_id)}/correct`, 'POST', { statement: statement.trim(), expected_version: correction.version, source_refs: [{ type: 'user_input', ref: `web-session:${sid}`, thread_id: tid }] });
      setCorrection(null); await loadMemories();
    } catch (e) { setError(e instanceof PersonalApiError && e.status === 409 ? '记忆已更新，请刷新后重新纠正。' : e instanceof Error ? e.message : '纠正失败'); }
    finally { setBusy(false); }
  }

  return <section className="personal-page" aria-labelledby="personal-title">
    <header className="personal-heading"><div><h1 id="personal-title">从目标开始。</h1><p><strong>项目助理</strong><span>可以跨项目提问，也可以在这里修改你的偏好。</span></p></div><div className="personal-state"><span role="status" aria-live="polite">{connection}</span>{provider === 'UNCONFIGURED' && <span className="personal-provider">网页尚未接入回复模型</span>}</div></header>
    {error && <div role="alert" className="personal-error">{error}<button onClick={() => setRefresh(v => v + 1)}>重新连接</button></div>}
    <div className="personal-layout">
      <section className="personal-conversation" aria-label="持续对话">
        <div className="personal-threadbar"><label htmlFor="personal-thread">当前对话</label><select id="personal-thread" value={thread} disabled={busy || !session} onChange={e => setThread(e.target.value)}>{threads.map((t, i) => <option key={t.thread_id} value={t.thread_id}>{t.title || '对话'}{threads.filter(other => other.title === t.title).length > 1 ? ' · ' + (i + 1) : ''}</option>)}</select><button disabled={busy || !connected} onClick={() => void newThread()}>新对话</button></div>
        <div className="personal-history" role="log" aria-label="历史消息" aria-live="polite">
          {!messages.length && <p className="personal-empty">说说你想完成什么。比如，帮我整理本周还在等我决定的事项。</p>}
          {messages.map(m => <article key={m.message_id} className={`personal-message personal-${m.role}`}><span className="personal-speaker">{m.role === 'user' ? '你' : '项目助理'}{m.proposal && <em>{Object.prototype.hasOwnProperty.call(routeLabels, m.proposal.route) ? routeLabels[m.proposal.route] : '处理建议'}</em>}</span><p>{m.content}</p>{m.proposal?.route === 'project' && typeof m.response?.effect.project_id === 'string' && <a className="personal-project-result" href={`/workspace/organization?project=${encodeURIComponent(m.response.effect.project_id)}`}>查看项目 · {statusText(m.response.effect.status) || '查看规划'}</a>}</article>)}
        </div>
        <form className="personal-compose" onSubmit={e => { e.preventDefault(); void send(); }}>
          <label htmlFor="personal-message">发送消息</label><textarea id="personal-message" ref={textarea} value={draft} onChange={e => setDraft(e.target.value)} maxLength={20000} rows={3} placeholder="说说你需要什么，简单请求直接处理。" onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} />
          <div><small>Enter 发送，Shift + Enter 换行</small><button type="submit" disabled={!connected || busy}>{busy ? '正在保存…' : '发送'}</button></div>
          {notice && <p className="personal-notice" role="status">{notice}</p>}
        </form>
      </section>
      <aside className="personal-context" aria-label="个人上下文">
        <nav aria-label="个人上下文视图"><button aria-pressed={tab === 'briefing'} onClick={() => setTab('briefing')}>跨项目简报</button><button aria-pressed={tab === 'memory'} onClick={() => setTab('memory')}>记忆与偏好</button></nav>
        {tab === 'memory' ? <div className="personal-context-body"><h2>用户记忆</h2><label htmlFor="personal-query">检索记忆</label><input id="personal-query" value={query} onChange={e => setQuery(e.target.value)} placeholder="关键词" />{!memories.length && <p className="personal-empty">没有匹配记忆。可以在 Codex 或 DeepSeek Harness 对话中明确告诉助理你的偏好。</p>}{memories.map(memory => <article className="personal-memory" key={memory.memory_id}><h3>{memory.normalized_key === 'language' ? '语言偏好' : '已记录的偏好'}</h3><p>{memory.statement}</p><small>版本 {memory.version} / {memory.verification_status === 'USER_STATED' ? '用户明确提供' : '未经人工抽验'}</small><details><summary>技术详情</summary><small>记录名称 {memory.normalized_key}</small><pre>{JSON.stringify(memory.source_refs, null, 2)}</pre></details><button onClick={() => { setCorrection(memory); setStatement(memory.statement); }} aria-label={'修改 ' + (memory.normalized_key === 'language' ? '语言偏好' : memory.statement)}>修改偏好</button></article>)}{correction && <form className="personal-correction" onSubmit={e => { e.preventDefault(); void saveCorrection(); }}><label htmlFor="personal-correction">纠正内容</label><textarea id="personal-correction" value={statement} onChange={e => setStatement(e.target.value)} required maxLength={10000} /><button type="submit" disabled={busy}>保存纠正</button><button type="button" onClick={() => setCorrection(null)}>取消</button></form>}</div> : <div className="personal-context-body"><h2>跨项目简报</h2>{briefing ? <>
          {!briefing.decisions.length && !briefing.open_items.length && !briefing.pending_triggers?.length && <p>目前没有需要你决定或跟进的事。</p>}
          <BriefingList title="待我决定" items={briefing.decisions} />
          <BriefingList title="待跟进" items={briefing.open_items} />
          <BriefingList title="我的项目" items={briefing.projects} kind="project" />
          <BriefingList title="定时跟进" items={briefing.routines} />
          <BriefingList title="交付记录" items={briefing.deliveries} kind="delivery" projects={briefing.projects} />
          <BriefingList title="报告" items={briefing.reports} />
          <small>{briefing.review_note}</small>
        </> : <p>正在读取简报…</p>}</div>}
        {tab === 'briefing' && briefing && Boolean(briefing.pending_triggers?.length || briefing.routine_reports?.length) && <RoutineActivity pending={briefing.pending_triggers ?? []} reports={briefing.routine_reports ?? []} />}
        {profile && <footer>时区 {profile.timezone}<span>主动模式：{profile.proactive_mode === 'observe' ? '观察（默认静默）' : '辅助'}</span></footer>}
      </aside>
    </div>
  </section>;
}

function BriefingList({ title, items, kind, projects }: { title: string; items: Item[]; kind?: 'project' | 'delivery'; projects?: Item[] }) {
  if (!items.length) return kind === 'project' ? <p>还没有项目</p> : null;
  return <section className="personal-briefing-group"><h3>{title}<span>{items.length}</span></h3>
    <ul>{items.map((item, index) => {
      const label = [item.title, item.reason, item.name, item.summary].find(v => typeof v === 'string' && v.trim());
      const delivery = kind === 'delivery';
      const project = delivery && typeof item.project_id === 'string' ? projects?.find(p => p.project_id === item.project_id) : undefined;
      const name = typeof item.name === 'string' && item.name.trim() ? item.name.trim() : undefined;
      const caption = delivery
        ? [project?.title, name ? assetTitle(name, undefined, index+1) : `交付文件 ${index+1}`].filter(x => typeof x === 'string' && x.trim()).join(' · ')
        : String(label ?? `事项 ${index+1}`);
      const id = item.item_id ?? item.decision_id ?? item.artifact_id ?? item.report_id ?? item.project_id;
      return <li key={index}>
        {kind === 'project' && typeof item.project_id === 'string'
          ? <a href={`/workspace/organization?project=${encodeURIComponent(item.project_id)}`}>{String(label ?? `项目 ${index+1}`)}</a>
          : <span>{caption}</span>}
        {typeof item.status === 'string' && <small>{statusText(item.status)}</small>}
        {(typeof id === 'string' || typeof item.status === 'string' || (delivery && name)) && <details><summary>技术详情</summary>
          {delivery && name && <small>文件名 {name}</small>}
          {typeof item.project_id === 'string' && id !== item.project_id && <small>项目编号 {item.project_id}</small>}
          {typeof id === 'string' && <small>编号 {id}</small>}
          {typeof item.status === 'string' && <small>原始状态 {item.status}</small>}
        </details>}
      </li>;
    })}</ul>
  </section>;
}

function RoutineActivity({ pending, reports }: { pending: Item[]; reports: Message[] }) {
  return <section className="personal-routine-activity" aria-label="自动跟进记录">
    <h3>自动跟进记录</h3>
    {!pending.length && !reports.length && <p>没有待处理触发或应用内汇报</p>}
    {pending.map(item => <article key={String(item.trigger_id)}><strong>{item.waiting_status === 'HOST_PROCESSING' ? '应用正在处理' : '等待应用处理'}</strong><details><summary>技术详情</summary><small>触发编号 {String(item.trigger_id)}</small><small>来源 {String(item.source_id)}</small></details></article>)}
    {reports.map(report => <article key={report.message_id}><strong>已汇报</strong><p>{report.content}</p><details><summary>技术详情</summary><small>来源对话 {report.source_session_id}</small><small>触发编号 {report.source_trigger_id}</small><pre>{JSON.stringify(report.source_refs ?? [], null, 2)}</pre></details></article>)}
  </section>;
}
