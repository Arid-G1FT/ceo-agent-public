export type Receipt = {status:string; reason:string; ref?:string|null};
export type RoundTrail = {schema:number; project_id:string; iteration_id:string|null; intent:Receipt; approval:Receipt;
  orders:{task_id:string; attempt_id:string|null; historical_review_ref?:string|null; steps:Record<string,Receipt>; first_gap:string|null}[];
  owner_acceptance:Receipt};

const stages = {dispatch:'派单',claim:'领取',start:'实际开工',submission:'提交实物',independent_review:'独立评审'};
const status:Record<string,string>={RECORDED:'有记录',MISSING:'暂无回执',UNVERIFIED:'未核实',INACTIVE:'当前不生效',CONFLICT:'记录不一致'};
const reasons:Record<string,string>={NO_SCOPE_RECEIPT:'无当前范围批准回执',SCOPE_OR_ROUND_MISMATCH:'回执不属于当前范围或轮次',
  ROUND_ID_UNAVAILABLE:'轮次编号缺失或无效，无法确认是否属于本轮',
  APPROVAL_TIME_UNAVAILABLE:'批准回执核验时间不可用',
  SCOPE_NOT_ACTIVE:'授权当前不生效',NO_CLAIM:'没有本工单的领取回执',NO_START_RECEIPT:'没有明确开工回执',
  NO_SUBMISSION:'尚无实物提交',NO_INDEPENDENT_REVIEW:'尚无独立评审',ORDER_MISMATCH:'工单不属于本项目',
  CLAIM_MISMATCH:'领取人与当前工单记录不匹配',ARTIFACT_EVIDENCE_MISMATCH:'实物与证据不匹配',REVIEWED_EVIDENCE_CHANGED:'当前证据与独审时的版本不同',ORIGINAL_CHANGED_OR_UNAVAILABLE:'原件已改变、归属不符或无法读取',
  ORIGINAL_DIGEST_MISMATCH:'当前原件内容与提交时不同',ORIGINAL_BINDING_MISMATCH:'当前文件与提交记录的归属或位置不符',
  ORIGINAL_MISSING:'原件已不在登记位置，不能核实当前内容',ORIGINAL_UNAVAILABLE:'原件暂时无法读取，不能判断内容是否改变',
  VERIFICATION_BUDGET:'本次快照的核对容量已用完',REVIEW_STAMPS_UNAVAILABLE:'缺少可验证的原件或证据版本记录',
  REVIEW_NO_LONGER_VERIFIABLE:'当前无法确认该次独审仍适用',REVIEW_MISMATCH:'评审对象不匹配',
  NO_INDEPENDENT_PASS:'没有可核实的独审通过结论',NO_INTENT:'尚无本轮目标',NO_USER_ACCEPTANCE_SOURCE:'本视图没有用户验收凭据'};
function mark(r:Receipt) {
  return <>{status[r.status] ?? '未核实'}{reasons[r.reason] && '：'+reasons[r.reason]}{r.ref && <> · <code>{r.ref}</code></>}</>;
}
export function RoundReceiptTrail({trail,titles,fresh=true}:{trail:RoundTrail;fresh?:boolean;titles:Record<string,string>}) {
  return <details><summary>从目标到验收：本轮回执</summary>
    {!fresh && <p role="status">显示最后读取的回执，不代表当前正在执行。</p>}
    <p>目标：{mark(trail.intent)}；范围批准：{mark(trail.approval)}</p>
    {!trail.orders.length && <p>尚无本轮正式工单。登记不等于开工。</p>}
    {trail.orders.map(o=><section key={o.task_id}><h4>{titles[o.task_id] ?? o.task_id}</h4>
      <p>{o.first_gap ? '第一处待核对：'+(stages[o.first_gap as keyof typeof stages] ?? '未知阶段') : '工单各阶段均有记录'}</p>
       {o.historical_review_ref && <p>历史独审回执：<code>{o.historical_review_ref}</code>。与当前原件是否仍通过核对分开记录。</p>}
      {o.steps.independent_review?.reason==='VERIFICATION_BUDGET' && <p><a href={'/api/v1/workbench/projects/'+encodeURIComponent(trail.project_id)+'?verify_order='+encodeURIComponent(o.task_id)} target="_blank" rel="noreferrer">单独核对本工单（只读核对明细）</a></p>}
      <ol>{Object.entries(stages).map(([k,label])=><li key={k}>{label}：{mark(o.steps[k])}</li>)}</ol></section>)}
    <p>用户验收：{mark(trail.owner_acceptance)}。工单独审不替代用户试用。</p>
  </details>;
}
