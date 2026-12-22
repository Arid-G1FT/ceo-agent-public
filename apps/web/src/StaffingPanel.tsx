import { useState } from 'react';

type Mode = 'solo' | 'specialists' | 'parallel';
const modeNames: Record<Mode, string> = {solo: '单执行者', specialists: '按需专家', parallel: '多人并行'};
export type Profile = {task_family: string; model_version: string; tools: string[]; size: string;
  independent_units: number; max_workers: number; risk: string; specialties: string[];
  managed_solo?: boolean; preference: string; reference_projects: string[]; share_aggregate: boolean};
export type Staffing = {
  mode: Mode; suggested: Mode; selection: 'owner' | 'automatic'; total: number;
  review_level?: string; cases: number; first_pass: number; defects: number; rework: number; interrupted: number;
  interventions: number; unattended: number; uncertainty: string; model_version: string;
  since: string | null; until: string | null; alternatives: Record<Mode, string>; required_specialties: string[];
  roles: {workers: number; managers: number; reviewers: number; root: number; experts: number};
  measured: {orders: number; actual_participants: number; native_calls: number; measured_calls: number;
    input_tokens: number; timed_calls: number; summed_call_seconds: number; verified?: boolean};
};
export function StaffingPanel({advice: a, editable, initial, profile, save}: {
  advice?: Staffing; editable: boolean; initial?: string; profile?: Profile; save: (m: string, p?: Profile) => Promise<void>;
}) {
  const [mode, setMode] = useState(initial ?? 'auto'), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const defaults: Profile = profile ?? {task_family: '', model_version: '', tools: ['text', 'files'],
    size: 'small', independent_units: 1, max_workers: 1, risk: 'normal', specialties: [], preference: 'auto', reference_projects: [], share_aggregate: false};
  const [facts, setFacts] = useState<Profile>(defaults);
  const dirty = JSON.stringify(facts) !== JSON.stringify(defaults);
  const complete = Boolean(facts.task_family.trim() && facts.model_version.trim());
  const partial = dirty && !complete;
  return <section aria-label="团队选型"><h2>团队选型</h2>
    {editable && <><label>下一份计划的团队偏好 <select value={mode} onChange={e => setMode(e.target.value)}>
      <option value="auto">按证据推荐</option>{Object.entries(modeNames).map(([k, title]) =>
        <option key={k} value={k}>{title}</option>)}</select></label>{' '}
      <details><summary>按任务和模型实绩选型</summary>
        <label>任务类别<input maxLength={96} value={facts.task_family} onChange={e => setFacts({...facts, task_family: e.target.value})} /></label>
        <label>已登记的模型版本<input maxLength={96} value={facts.model_version} onChange={e => setFacts({...facts, model_version: e.target.value})} /></label>
        <label>项目规模<select value={facts.size} onChange={e => setFacts({...facts, size: e.target.value})}><option value="small">小</option><option value="medium">一般</option><option value="large">复杂</option></select></label>
        <label>独立可写模块<input type="number" min={1} max={16} value={facts.independent_units} onChange={e => setFacts({...facts, independent_units: Number(e.target.value)})}/></label>
        <label>执行者上限<input type="number" min={1} max={16} value={facts.max_workers} onChange={e => setFacts({...facts, max_workers: Number(e.target.value)})}/></label>
        <label>指定会诊专业（逗号分隔）<input defaultValue={facts.specialties.join(', ')} onChange={e => setFacts({...facts, specialties: e.target.value.split(/[,，]/).map(s => s.trim()).filter(Boolean)})}/></label>
        <label>风险<select value={facts.risk} onChange={e => setFacts({...facts, risk: e.target.value})}><option value="normal">常规</option><option value="high">高风险</option></select></label>
        <label>比较用历史项目号（自愿分享）<input defaultValue={facts.reference_projects.join(', ')} onChange={e => setFacts({...facts, reference_projects: e.target.value.split(/[,，]/).map(s => s.trim()).filter(Boolean)})}/></label>
        <label><input type="checkbox" checked={Boolean(facts.managed_solo)} onChange={e => setFacts({...facts, managed_solo: e.target.checked})}/>单执行者方案允许原生协调者启动自动推进（须另经实施批准）</label>
        <label><input type="checkbox" checked={facts.share_aggregate} onChange={e => setFacts({...facts, share_aggregate: e.target.checked})}/>允许后续项目参考本轮的汇总结果</label>
        <p>工具范围为本地文本和文件；不新增任何权限。</p>
      </details>{partial && <p role="alert">请补齐任务类别和已登记的模型版本后再保存，已填写的风险和专业不会丢弃。</p>}
      <button disabled={busy || partial || (!dirty && mode === (initial ?? 'auto'))} onClick={async () => {
        setBusy(true); setError(''); try { await save(mode, complete ? {...facts, preference: mode} : undefined); } catch { setError('未保存，请刷新核对当前规划版本。'); } finally { setBusy(false); }
      }}>保存团队偏好</button><p>仅影响新计划，不授予权限，不改派在途工单。</p>{error && <p role="alert">{error}</p>}</>}
    {a && <>
      <p>{a.selection === 'owner' ? '按机主指定' : '按证据推荐'}：{modeNames[a.mode]}。预计 {a.total} 席：
        根协调 {a.roles.root}、负责人 {a.roles.managers}、执行者 {a.roles.workers}、会诊专家 {a.roles.experts}、独审 {a.roles.reviewers}。</p>
      <p>复核强度：{a.review_level === "enhanced" ? "高风险：独审核对失败模式和恢复证据" :
        a.review_level === "specialty" ? "指定专业会诊与独审" : "标准独立复核"}。</p>
      <p>模型版本 {a.model_version}。{a.uncertainty === 'supported' ? '有同类任务证据' :
        a.uncertainty === 'quality_degraded' ? '有返工、中断或未首验通过记录' : '同类证据不足，选型为暂定'}。</p>
      <p>同类样本 {a.cases}：首验通过 {a.first_pass}、缺陷 {a.defects}、返工 {a.rework}、中断 {a.interrupted}、
        机主介入 {a.interventions}、无人值守完成 {a.unattended}。{a.since && a.until && a.since + ' 至 ' + a.until}</p>
      <ul>{Object.entries(a.alternatives).map(([key, value]) =>
        <li key={key}>{modeNames[key as Mode]}：{value}</li>)}</ul>
      <p>实际有已应用回执的参与者 {a.measured.actual_participants} 人；原生调用记录 {a.measured.native_calls} 条，
        其中 {a.measured.measured_calls} 条有输入用量，共 {a.measured.input_tokens} tokens；
        {a.measured.timed_calls} 条有计时，累计 {a.measured.summed_call_seconds} 秒（非墙钟耗时）。</p>
      {a.measured.verified === false && <p role="status">执行记录未通过账本核对，不作为能力证据。</p>}
    </>}
  </section>;
}
