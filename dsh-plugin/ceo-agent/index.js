import { defineTool } from '@deepseek-ai/dsh-tools'
import { attachNativeObservation } from './l1-native-events.js'
import { attachChatFinal } from './chat-final.js'
import { runHelper } from './client.js'
import { createCloudProjectClient } from './cloud-project.js'
import { managedBranches, runtimeInvoker, ordinaryDispatch, isOrdinaryDispatchChild } from './routing.js'

export const name = 'dsh-ceo-agent'
export const inject = ['tools']

const output = {
  schema: { type: 'object', additionalProperties: true },
  render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
}

function cardTitle(name, args) {
  if (name === 'ceo_agent_host' && args.action === 'chat-final') return '已复核定稿'
  if (name === 'ceo_agent_host' && args.action === 'kickoff-report') return '审批请求'
  if (name === 'ceo_agent_decisions') return '待决策'
  if (name === 'ceo_agent_artifacts') return '交付产物'
  if (name === 'ceo_agent_open_dashboard') return '云工作台'
}

function tool(name, description, parameters, command, timeoutMs = 25000, runCloud, branches, nativeObservation, autoDispatch, chat) {
  const longRunning = timeoutMs > 25000
  const listMetadata = name === 'ceo_agent_decisions' || name === 'ceo_agent_artifacts' ? new WeakMap() : null
  return defineTool({
    name,
    description,
    parameters,
    output: {
      ...output,
      presentationMeta(args, value) {
        if (!cardTitle(name, args)) return null
        if (name === 'ceo_agent_open_dashboard') return { url: value.url, opened: value.browser_opened === true }
        const meta = { authority: 'LOCAL_KERNEL' }
        if (name === 'ceo_agent_host') {
          if (args.action === 'chat-final') return { ...meta, final: value.final }
          if (typeof value.local_report_url === 'string') meta.url = value.local_report_url
          return meta
        }
        const { items } = value
        const { authority, location, project_id, detail_url } = listMetadata?.get(args) ?? {}
        if ((authority !== undefined && authority !== meta.authority)
            || (project_id !== undefined && project_id !== args.project_id)
            || !Array.isArray(items) || !items.every(item => item && typeof item === 'object' && !Array.isArray(item))) return meta
        if (authority === meta.authority && project_id && typeof location === 'string' && typeof detail_url === 'string') {
          Object.assign(meta, { location, project_id, detail_url })
        }
        return { ...meta, count: items.length, pending: items.filter(item => item.status === 'PENDING').length }
      },
    },
    presentCall(args) {
      const title = cardTitle(name, args)
      if (title) return { card: 'generic', kind: 'read', title }
    },
    presentResult(args, result) {
      const title = cardTitle(name, args)
      if (!title) return
      if (result.isError) return { card: 'generic', title: `🔴 ${title}读取失败` }
      const meta = result.meta || {}
      if (args.action === 'chat-final') {
        return { card: 'generic', title, content: [{ type: 'text', text: '请在原对话的定稿卡片确认查看全文。' }] }
      }
      const scope = meta.authority === 'LOCAL_KERNEL' ? '\n来源：本机 Kernel' : ''
      if (!meta.url && !Number.isSafeInteger(meta.count)) {
        return { card: 'generic', title: `${title}详情不可用`, content: [{ type: 'text', text: scope.trim() }] }
      }
      const status = name === 'ceo_agent_decisions' && meta.pending ? '🟠' : '🔵'
      const detail = meta.url ? `${meta.opened ? '已在浏览器打开' : '打开'}：${meta.url}`
        : name === 'ceo_agent_decisions' ? `待处理 ${meta.pending} 项，共 ${meta.count} 项。`
          : `已登记 ${meta.count} 项。验收状态以独立评审为准。`
      const project = args.project_id ? `\n项目：${args.project_id}` : ''
      const detailUrl = meta.detail_url ? `\n详情：${meta.detail_url}` : ''
      return { card: 'generic', title: `${status} ${title}`, content: [{ type: 'text', text: detail + scope + project + detailUrl }] }
    },
    timeoutMs,
    async execute(args, exec) {
      if (name === 'ceo_agent_host' && isOrdinaryDispatchChild(exec.agent)) {
        if (!autoDispatch) throw new Error('unbound native child')
        return autoDispatch.child(exec.agent,args.action,JSON.parse(args.payload || '{}'),exec)
      }
      if (name === 'ceo_agent_host' && args.action === 'l1-native-events') return nativeObservation(args, exec)
      if (name === 'ceo_agent_coordinator' && args.action.startsWith('draft-')) {
        throw new Error('Local draft dispatch is Codex only')
      }
      if (runCloud && args.target === 'cloud') {
        return await runCloud(args, { signal: exec.signal, session: exec.agent?.id })
      }
      if (name === 'ceo_agent_host') {
        const payload = JSON.parse(args.payload || '{}')
        if (args.action === 'chat-final') {
          if (!chat) throw new Error('当前宿主不支持定稿卡片。')
          return chat.prepare(exec.agent, payload, exec.signal)
        }
        if (args.action === 'declare-text-root') {
          if (!autoDispatch) throw new Error('native dispatch unavailable')
          return autoDispatch.declareTextRoot(exec.agent,payload,exec)
        }
        if (args.action === 'dispatch-next') {
          if (!autoDispatch) throw new Error('native dispatch unavailable')
          return autoDispatch.next(exec.agent,payload,exec)
        }
        if (['dispatch-ready','dispatch-not-started','dispatch-observed','dispatch-file-check'].includes(args.action)) throw new Error('native adapter control is emitted by the adapter only')
        if (args.action.startsWith('branch-')) {
          if (!branches || !exec.agent?.id) throw new Error('managed DSH branch execution not enabled')
          if (args.action === 'branch-order') return branches.order(exec.agent)
          if (args.action === 'branch-start') {
            const activation = await branches.start(exec.agent, payload, exec.signal)
            return { child_id: activation.childId, message_id: activation.messageId, status: 'ADMITTED' }
          }
          if (args.action === 'branch-select') return branches.select(exec.agent, payload, exec.signal)
          if (args.action === 'branch-status') return branches.status(exec.agent, payload)
          if (args.action === 'branch-reattach') return branches.reattach(exec.agent, payload)
          throw new Error('unknown managed branch action')
        }
        const nativeId = exec.agent?.id
        const identity = typeof nativeId === 'string' && nativeId.length
          ? { harness: 'dsh', provider_session_id: nativeId, agent_id: nativeId } : null
        if (args.action === 'identity') {
          if (!payload || Array.isArray(payload) || Object.keys(payload).length) throw new Error('identity takes no arguments')
          return { status: identity ? 'OBSERVED' : 'UNAVAILABLE', identity,
            source_ref: 'ToolRunContext.agent.id', identity_assurance: 'HOST_RUNTIME_OBSERVED_NOT_CRYPTOGRAPHIC',
            review_note: '未经人工抽验' }
        }
        if (identity && payload.identity && Object.keys(identity).some(key => payload.identity[key] !== identity[key])) {
          throw new Error('host identity must match current native Agent; each Worker/Reviewer must submit its own result')
        }
      }
      const result = await runHelper(command(args), {
        signal: exec.signal,
        timeoutMs: longRunning ? 130000 : 20000,
        env: longRunning ? { CEO_AGENT_REQUEST_TIMEOUT: '125' } : {},
      })
      if (!listMetadata) return result
      const { items, authority, location, project_id, detail_url } = result ?? {}
      if (!Array.isArray(items)) throw new Error('本机列表响应缺少 items')
      // Native uses the same args for execution and presentation, but snapshots the result first.
      listMetadata.set(args, { authority, location, project_id, detail_url })
      return { items }
    },
  })
}

export function apply(ctx, config = {}) {
  const legacy = config.legacy === true
  const chat = attachChatFinal(ctx)
  const nativeObservation = attachNativeObservation(ctx, config.nativeObservations === true)
  const branches = config.managedRoutes === true ? managedBranches(ctx, runtimeInvoker(runHelper)) : null
  const autoDispatch = typeof ctx.on === 'function' && typeof ctx.get === 'function'
    ? ordinaryDispatch(ctx,(action,payload,signal)=>runHelper(['host',action,'--payload',JSON.stringify(payload)],{signal})) : null
  if (branches) {
    for (const { providers, adapter, offline = false } of config.managedAdapters ?? []) {
      branches.register(providers, adapter, { offline })
    }
  }
  const cloudProject = createCloudProjectClient('dsh')
  ctx.tools.register(tool('ceo_agent_status', '查看本机服务和系统状态。provider 仅为旧版 Kimi Code CLI 的计数和上限，不代表 DSH 的模型用量或可用额度。', {}, () => ['status']))
  ctx.tools.register(tool('ceo_agent_projects', '列出 CEO Agent 中的项目。', {}, () => ['projects']))
  if (legacy) ctx.tools.register(tool('ceo_agent_create_project', '创建 CEO Agent 项目；只创建项目，不自动执行。', {
    title: { type: 'string', required: true, description: '项目标题' },
    goal: { type: 'string', required: true, description: '可验证的项目目标' },
    constraints: { type: 'string', description: '约束，多个约束用英文逗号分隔' },
    deliverables: { type: 'string', description: '预期交付物，多个交付物用英文逗号分隔' },
  }, args => ['create', '--title', args.title, '--goal', args.goal, '--constraints', args.constraints || '', '--deliverables', args.deliverables || '']))
  if (legacy) ctx.tools.register(tool('ceo_agent_plan', '为指定 CEO Agent 项目生成任务计划，不自动执行。', {
    project_id: { type: 'string', required: true, description: '项目 ID' },
    complex: { type: 'boolean', description: '是否使用复杂任务规划' },
  }, args => ['plan', args.project_id, ...(args.complex ? ['--complex'] : [])]))
  ctx.tools.register(tool('ceo_agent_tasks', '列出指定项目的任务、状态、依赖和执行记录 ID，用于核验 DONE 与下游解锁。', {
    project_id: { type: 'string', required: true, description: '项目 ID' },
  }, args => ['tasks', args.project_id]))
  if (legacy) ctx.tools.register(tool('ceo_agent_run_task', '执行指定 CEO Agent 任务。默认使用 Fake，不消耗模型额度；只有显式指定 kimi 才允许真实调用。', {
    task_id: { type: 'string', required: true, description: '任务 ID' },
    provider: { type: 'string', enum: ['fake', 'kimi'], default: 'fake', description: '执行器：默认 fake；真实执行须显式选择 kimi' },
  }, args => ['run', args.task_id, '--provider', args.provider || 'fake'], 135000))
  if (legacy) ctx.tools.register(tool('ceo_agent_run_ready', '并发执行指定项目中所有当前 READY 且依赖已满足的任务；没有可执行任务时返回空集。默认使用 Fake。', {
    project_id: { type: 'string', required: true, description: '项目 ID' },
    provider: { type: 'string', enum: ['fake', 'kimi'], default: 'fake', description: '执行器：默认 fake；真实执行须显式选择 kimi' },
  }, args => ['run-ready', args.project_id, '--provider', args.provider || 'fake'], 135000))
  ctx.tools.register(tool('ceo_agent_attempt', '读取执行记录及其证据和最终评审详情，用于核验任务收口依据。', {
    attempt_id: { type: 'string', required: true, description: '执行记录 ID' },
  }, args => ['attempt', args.attempt_id]))
  if (legacy) ctx.tools.register(tool('ceo_agent_add_evidence', '把指定交付物作为证据附加到任务执行记录；同一执行记录重复附加同一交付物会返回已有证据。', {
    attempt_id: { type: 'string', required: true, description: '执行记录 ID' },
    artifact_id: { type: 'string', required: true, description: '交付物 ID' },
    statement: { type: 'string', required: true, description: '该证据支持的可核验结论' },
  }, args => ['evidence', args.attempt_id, '--artifact-id', args.artifact_id, '--statement', args.statement]))
  if (legacy) ctx.tools.register(tool('ceo_agent_submit_review', '提交不调用模型的 AGENT_SELF_REVIEW；每个执行记录只能最终评审一次，阻塞后须重新执行新 attempt。结论未经人工抽验。', {
    attempt_id: { type: 'string', required: true, description: '执行记录 ID' },
    reviewer_id: { type: 'string', required: true, description: '独立评审者标识' },
    evidence_refs: { type: 'string', description: '评审引用的证据 ID，多个 ID 用英文逗号分隔' },
    findings: { type: 'string', description: 'JSON 数组字符串；阻塞性发现可使用 severity=high 或 severity=blocker', default: '[]' },
  }, args => ['review', args.attempt_id, '--reviewer-id', args.reviewer_id, '--evidence-refs', args.evidence_refs || '', '--findings', args.findings || '[]']))
  if (legacy) ctx.tools.register(tool('ceo_agent_auto_review', '调用真实 Kimi 对指定执行记录进行独立评审，会消耗模型额度；调用前必须已有证据且尚未最终评审。', {
    attempt_id: { type: 'string', required: true, description: '执行记录 ID' },
  }, args => ['auto-review', args.attempt_id], 135000))
  ctx.tools.register(tool('ceo_agent_decisions', '查询本机 Kernel 的待审批或历史决策；不会代替用户批准。', {
    project_id: { type: 'string', description: '可选项目 ID，用于筛选' },
  }, args => ['decisions', ...(args.project_id ? ['--project-id', args.project_id] : [])]))
  ctx.tools.register(tool('ceo_agent_artifacts', '列出本机 Kernel 中指定项目的交付物。', {
    project_id: { type: 'string', required: true, description: '项目 ID' },
  }, args => ['artifacts', args.project_id]))
  ctx.tools.register(tool('ceo_agent_feedback', '记录 CEO Agent 使用反馈；敏感字段会脱敏，状态保持 OPEN。', {
    message: { type: 'string', required: true, description: '问题或改进反馈' },
    project_id: { type: 'string', description: '可选的关联项目 ID' },
  }, args => ['feedback', '--message', args.message, '--project-id', args.project_id || '']))
  const coordinatorGuide = [
    'payload 是 JSON 对象字符串。先复用当前的原生会话映射和已有对话线程，缺少映射时用 ceo_agent_host 的 identity 获取身份，再调用 session {harness, provider_session_id}。',
    'status {} 查状态，threads {session_id} 列已有线程，thread {session_id, title?} 只在需要新线程时调用，thread-read {thread_id} 读取原话。',
    'send {session_id, thread_id, content, dedupe_key} 原样保存本次需求，保留换行。收到 SAVED_AWAITING_REPLY 表示 API 返回 UNCONFIGURED，原话已保存。记下 message_id，由当前宿主回答，不必重发。需要核对时用 thread-read。',
    '定向补证另带 inspection_for={project_id,task_id,attempt_id,review_id}。按 ceo_agent_host 的指引核对最新通过的报告。报告换版不得自动改绑或重发旧材料，须由用户针对新报告重新补证。',
    '首次开工范围确认后，原需求只用 send 登记一次，已保存就复用回执。单纯表示同意的回复留在宿主对话，不另用 send 创建待办。若有新条件，先核对变化并确认新范围。',
    'respond {message_id, session_id, content, dedupe_key, proposal} 记录对原消息的回复。登记项目时，原需求仍待回复就使用它的 message_id，不能用后面的同意句代替。原消息已回复则不得重复作答。新消息明确要求按原条件建项目时，核对所指需求后回复新消息，指代不清先问用户。不同消息各用独立的 dedupe_key。proposal 含 route、reason、payload。对同一请求重试时保持原 dedupe_key。',
    '普通回答用 direct_answer，proposal.payload 为 {} 空对象。先用 ceo_agent_projects 查看本机项目并复用用户指向的项目。',
    '用户明确需要新项目时用 project，proposal.payload 含 title、goal，可选 constraints、expected_deliverables，登记一份空草稿。goal 保留影响交付的业务条件。constraints 会随领取发给所有执行者。逐项保留共享约束，分清读、写、工具联网和对外发送。内部材料的具体内容不能写进共享字段，只写入相应任务描述。用户仅禁止工具联网时，照此保留，不扩大成禁止使用模型服务。expected_deliverables 只列用户要的成果，内部复核不另算交付。省略 plan。需要原生分工时再使用 ceo_agent_host 的 plan，依照真实范围和开工审批。',
  ].join(' ')
  const nativePlanGuide = '普通 L1 先在对话中向用户说明分工与依赖、独立复核、宿主与模型、工作目录、读写范围和可能消耗的模型额度。用职责说明谁做什么，不用接口字段名。仅获授权规划时不得调用 plan，它会冻结分工并启用项目。'
    + '在原有分工核对中，对有条件的后项逐前件列明开工条件原句、谁独审、接收角色及后项任务、接收哪份原件或只传开工信号。没有额外条件的前件写明等前项完成。'
    + '有条件的工单默认只传开工信号。只有原话同时明确唯一的接收角色和具体原件，且该原件能对应到单一前件，才按原话交该件。例如「请把 report.txt 交给撰稿组。」若文件出自唯一前件且撰稿组能唯一对应接收角色及任务，只交这一份。原话没点名、否定交接、含糊或冲突时只传开工信号。'
    + '说明 DSH 当前选择的模型，无法确认时说未核实。工单禁止联网只约束执行工具。对话、执行和复核使用的模型仍可能由远程服务提供并计费。不要凭本地项目或会话身份承诺离线或免费。说明 DSH 额度时不要引用 Kimi 计数。'
    + '经用户确认后，纯文字项目先查现有工具回执。同一活跃根、当前模型、仅含 text 且已核实支持原生子任务时复用该回执。首次登记用 declare-text-root {}，将回执的 capability_id 作为 root_capability_id。若返回 409，保留项目草稿并说明冲突，不改写身份或权限重试。纯文字计划省略 dispatch_workspace，任务用 charter={"harness":"dsh","tools":["text"],"read":[],"write":[],"network":"deny"}。'
    + '用户明确批准这份开工范围后才可调用 plan {project_id, nodes, tasks, root_capability_id, dispatch_workspace?}，绑定真实根会话的能力。'
    + '每个节点含 key、title、profile、mission、reason、permissions。根用 router 或 project_manager，执行用 workflow_worker 或 explore_worker。复核节点的 profile 必须是 independent_reviewer，仅给执行节点加 review 权限不能让它成为独立复核者。根节点省略 parent，子节点用 parent 指向上级 key，权限不能超过上级。其他可选节点字段只有 non_goals、acceptance、budget。permissions 是字符串数组，纯文字示例为执行者 ["text"]、协调根与独立复核者 ["text","review"]。只有任务 charter 才是带 tools、read、write、network 的对象。'
    + '每项任务含 key、node（执行节点 key）、title、description、dependencies（前置任务 key 数组）、charter。把该项执行和复核所需的必要事实与条件写进 description，子任务看不到原聊天。不要复制整段对话或无关材料。公开任务不写内部细节，连反例也不要列。仅声明真实可用的能力。文本用 text，根会话 declare.tools、执行和复核节点 permissions 及执行任务显式指定的 charter.tools 都要包含它。'
    + '文件任务还需要根和执行者具备 files，绑定用户选定的规范绝对目录 dispatch_workspace。用相对路径限制范围，如 charter={"harness":"dsh","tools":["text","files"],"read":["materials"],"write":["deliveries"],"network":"deny"}，按授权替换示例。计划写文件前确认目标文件的父目录已存在。缺失时先说明需要准备的目录，不扩大权限。工具名和 read:路径 等标签不能代替以上声明。'
    + '不同受众各写一稿时，先逐份列出谁可以收到哪些原话，把每份选材和分工一起请用户确认。独立纯文字工单用 description={"excerpts":["该工单可用的原话片段"]} 代替自由描述。逐条原话直接取自登记项目的那条用户消息，标题 title 也用原文中的交付物短语。标题和摘录各自须能定位到唯一一处。内核核对出处，按原文顺序合并重叠摘录。只选本稿需要的事实和限制，不把整段需求或别人的材料列为反例。角色说明和共享约束同样要核对受众。材料不清楚先问，不猜。'
    + '只需等前项完成时保留普通依赖。若后项必须以复核通过的原件为准，先向用户说清谁核对、只传哪份结论、谁不能看底稿。普通纯文字工单用 reviewed_inputs={"前置任务key":"结论.txt"}，无附加开工条件时键与本单 dependencies 逐一对应，值为前置要单独提交的文字原件名，同一工单的输入名称不能重复。后项 description={"excerpts":["本单获准使用的用户原话"]}，标题也取原话，不写自由正文。不得预填尚未产生的结论、猜数或宣称已审，其他字段同样遵守。内部依据留在上游证据，不能混入交接原件。领取后由执行者 consume 实际版本，独审对照同一原件。'
    + '用户明确写出的开工前提必须在普通文字后项登记 start_conditions={"前置任务key":"完整条件原句"}，不能只把条件写进前件与后项的描述。每条条件须原文唯一、属于直接前件，两张工单的描述也都选入整句。有开工条件时，只把原话明确授权的交接登记在 reviewed_inputs，可只列出部分前件。普通无条件工单照常，未限定原件时可读取前件全部原件。必须由本人批准的事项、签收和对外授权仍由用户决定。'
    + 'WAITING_FOR_EVIDENCE 时向用户说明还缺什么、由谁补充与核实。准确的负面记录可通过，前提未单独核实就等候，不要轮询。仅用户明确补证或撤回旧依据，并同意原执行人和独审查看及再次核验时，保持原会话和线程，单独 send 那一条完整原话并带 inspection_for={project_id,task_id,attempt_id,review_id}，限定在这一次核验。若用户撤回仍有效的依据或补证，先登记变更，不要为找编号而派工。有对应项时，send 和 recheck 均使用 waiting 的 source_task_id、attempt_id、review_id，第一个值填入 task_id。没有对应 waiting 时，只读查询 ceo_agent_tasks 确认前件，用 ceo_agent_attempt 从新到旧核对其 review.conclusion 为 PASSED 的记录，取该前件的 task_id 和这次的 attempt_id、review_id。来源不明确就停下核实。这三个编号引用最近通过独立复核的报告，勿填入后续失败尝试的编号。'
    + '若上一轮仍在执行中或待独审，保留已登记的变更，告知用户正在等待，先不发 recheck。该轮结束或遇到版本冲突时，重新核对最近通过的报告。报告未变、补证仍为最新且未使用、原授权仍有效时，用原 message_id 和完整原文，在 respond 前调用 dispatch-next {project_id,recheck:{task_id,attempt_id,review_id,message_id,content}}。重派前身由 Kernel 决定。报告已换版时，不得自动改绑、替换编号或重发旧材料。若仍需核验，说明原因并请用户针对新报告重新补证。只在授权覆盖时，用新 inspection_for 和新 dedupe_key 登记这条新原话，取得新 message_id 后再按上述步骤核验。仅用 direct_answer 回应补充材料。勿转交无关材料，勿把补充当成授权。'
    + 'STARTED 只说明已记录启动。model_step 为 PAUSED 时，原子会话等待项目及系统均明确恢复后核对原回执，负责人不轮询派工、不重派、不自动恢复。READY 只反映观察时的状态。'
    + '若回执的 follow_up 含 UNANSWERED，用 from_task 和 to_task 的标题向用户说明「来自 A 给 B 的问题暂未回答」，提醒负责人跟进，不自动采纳，也不另加本人审批。按 collaboration_id 避免重复提醒。不要转交子会话或自动重问，原有审批要求不变。'
    + '已确认未启动后前提又变化，项目恢复后先用新调用编号发 dispatch-next {project_id,reconcile_dispatch_id}，填原 dispatch_id，按最新回执的 continuation 处理。收到 NOT_STARTED 且无 continuation 时先停，明确恢复并确认原批准仍有效时，仅用新调用编号执行 dispatch-next {project_id}。普通暂停不得重发 recheck、rework 或重试参数。若前提有变，先核对最新证据与批准范围。continuation 为 RECHECK 时用最新的完整 recheck，REWORK 时核实原质检未取消并用精确的 rework。RETRY 时核对原任务仍待重试且前项已重新满足，只用原 retry_task_id 和 retry_attempt_id 精确申请。原依据已更新则先重新核对，不能照抄旧请求。'
    + '收到 START_CHECK_UNCONFIRMED 表示本机未启动，内核尚未确认。留在原项目原根会话，若路由或工作区有变，先恢复原模型、提供方和工作区。用新调用编号单独请求 dispatch-next {project_id,reconcile_dispatch_id}，后一个字段取刚才返回的 dispatch_id。此请求只核对，不开工。重载后仅由当前活跃的同一根会话显式核对，失效根不代报。仅收到 NOT_STARTED 才可按上面步骤处理。启动结果不明、已启动或核对失败时不得重派，先查原执行状态，不自动重试。'
    + '从执行者的直属上级向上找，取最近设有 independent_reviewer 的一组，不得跳过。选定的复核者必须只读并有 text 权限。组内仅一名时可省略 reviewer，可由同一人复核多份成果。组内多名时，即使只有一人权限合格，也要在每张工单用 reviewer 指定该组复核节点的 key，开工前逐单列明由谁复核并请用户确认。未指定时不要猜测或擅改分组。tasks 只列非根执行者的工单。成果提交后，按批准范围继续调用 dispatch-next，由内核自动派发独立复核，不为复核加任务或依赖。协调根和独立复核者不单独派任务。计划未通过时，在原项目草稿中修正，不扩大权限。'
    + '计划通过后用 kickoff-report {project_id} 查当前报告（只返回元信息和本机报告链接）。展示链接和版本，先核对 plan 回执的 kickoff_report.revision 与 kickoff-report 回执的 revision 一致。对有开工条件的计划，用 plan 回执的 tasks[] 逐前件核对开工条件登记和原句、后项任务、指定原件或仅传信号。用后项的 node_id 和前件的 reviewer_node_id，在 nodes[] 按 node_id 查接收角色和实际独审（含内核自动选出的独审）。对照用户确认的分工，并按 plan 回执核对任务描述中的业务条件、读写范围和模型额度。条件未登记、所需明细缺失、版本或分工不一致、无法核实或审批不足时停止派工并说明差异。确认本次批准覆盖该版本后才能 dispatch-next {project_id}。同一项目的本次批准仍有效且覆盖完整范围时，无需重复询问。生成报告不代表获批。'
  for (const kind of ['coordinator', 'host']) {
    ctx.tools.register(tool(`ceo_agent_${kind}`, kind === 'coordinator'
      ? 'V2 持久对话、用户记忆和本机项目草稿登记。建项目只登记原需求，单纯同意开工不另发 send。当前宿主模型生成回复，禁止隐式 Kimi 调用。'
      : 'l1-native-events ({}) reads previous local native turn diagnostics only (opt-in); no authority. engineering-seat-providers ({}) 只读查正式席位支持，不授予写权。 Read existing project receipts with continuation-preview ({project_id}); read-only, never transfers a seat. dispatch-next ({project_id}) starts the next Kernel-selected native role on an explicitly bound ordinary L1 plan; no caller-selected roles. Explicit same-ticket retry only: dispatch-next ({project_id,retry_task_id,retry_attempt_id}) names the exact latest ended attempt; Kernel decides eligibility. After a lost native Reviewer, explicit dispatch-next ({project_id,recover_reviewer_dispatch_id,recover_reviewer_child_id,recover_reviewer_attempt_id}) may recover the same pending review only if the prior child is absent from the live native registry; never repeat worker work. Explicit final QA rework: dispatch-next ({project_id,rework:{task_id,attempt_id,review_id,qa_attempt_id,qa_review_id}}) reopens only the exact accepted prerequisite of a failed sole-consumer QA leaf within its frozen scope; no new task or permission. 普通 L1 纯文字根登记用 declare-text-root ({})，不派工。V2 宿主 Work Order/Result/独立 Review；action=identity 读取当前 DSH 会话身份，不能证明模型或费用。绑定计划后用 action=kickoff-report 只读核对该版本，读取不代表批准。各Agent自行提交，不能代传他人身份或自写DONE。持工单租约使用 peers/send/inbox/ack/resolve/consume/workspace。', {
      action: { type: 'string', required: true, description: kind === 'coordinator'
        ? '对话和项目登记使用 status、session、threads、thread、thread-read、send、respond。'
        : '仅用户明确要求在当前聊天交付指定定稿全文时，原负责人可用 chat-final {project_id,task_id,artifact_id,version}，每次一份。'
          + '从任务和交付物列表核对当前版本，同名时先按原件编号向用户澄清。AWAITING_OWNER 只表示卡片就绪，请用户点击确认。勿声称已交付。'
          + (branches ? '工单动作或 branch-start/branch-order/branch-status/branch-select/branch-reattach'
            : '冻结 V2 合同中的动作名') },
      payload: { type: 'string', default: '{}', description: kind === 'host'
        ? nativePlanGuide + 'V2 JSON 对象字符串。Automatically created dispatch-next child: identity, declare and claim each require payload `{}` (empty JSON object); the adapter supplies identity, role, attempt and lease from the actual reservation. Never supply those fields. Worker submit accepts only status, summary, artifacts, evidence, open_questions, cleanup_status; ordinary reviewer review accepts only conclusion, findings, unverified. 仅分到 review.start_conditions 的独审，在整份报告结论为 PASSED、没有未核实项和阻断性发现时，才可为有直接证据的条件另附 confirmed_conditions。退回报告、仍有未核实项或有阻断性发现时，省略该字段并照实提交 findings 和 unverified。缺少确认不能开工。 以上自动派发子会话规则优先，下面的完整声明和评审参数仅适用于普通手动会话。declare：将 identity 动作返回的真实 identity 对象嵌入 identity: {harness, provider_session_id, agent_id}，不要平铺身份字段；填写 model、实际 tools、sessions、subagents、cancel、resume、events、workspace、permission_coverage、permission_gaps、source_refs。review：attempt_id、identity、evidence_refs、conclusion、trace_id、idempotency_key；findings 是对象数组，例如 [{"severity":"info","reason":"核验依据"}]，不是字符串数组；无发现用 []，未核实项填 unverified。以本机 Kernel GET /openapi.json 的 CapabilityDeclaration、ReviewSubmission 及 packages/contracts/v2.py 为准。不得编造身份、能力或核验结果。'
        : coordinatorGuide },
    }, args => [kind, args.action, '--payload', args.payload || '{}'], 25000, undefined, branches, nativeObservation, autoDispatch, chat))
  }
  const projectId = { type: 'string', required: true, description: '项目 UUID' }
  const target = { type: 'string', enum: ['local', 'cloud'], default: 'local',
    description: '默认本机 Kernel。云端项目请选择 cloud，机主在云工作台确认。' }
  ctx.tools.register(tool('ceo_agent_open_dashboard', '打开项目的短期云工作台链接。机主需在网页认证。', {
    project_id: projectId,
  }, args => ['open-dashboard', args.project_id, '--open-in-browser']))
  for (const [name, action, description] of [
    ['subscribe_events', 'subscribe-events', '按游标读取项目事件；调用者可用 next_cursor 继续。'],
    ['get_handoff', 'get-handoff', '读取项目已有交接包。'],
    ['pause_project', 'pause-project', '请求暂停指定项目。'],
    ['resume_project', 'resume-project', '请求恢复指定项目。'],
  ]) {
    const params = { project_id: projectId, target,
      request_id: { type: 'string', description: '云端请求编号，用于在机主确认后取回结果' } }
    if (action === 'subscribe-events') params.cursor = { type: 'integer', description: '从上次 next_cursor 继续' }
    ctx.tools.register(tool(`ceo_agent_${name}`, description, params, args => [action, args.project_id,
      '--target', args.target || 'local', ...(args.cursor === undefined ? [] : ['--cursor', String(args.cursor)])],
    undefined, ({ project_id, cursor, request_id }, options) => cloudProject({ project_id, action: name, cursor, request_id }, options)))
  }
}
