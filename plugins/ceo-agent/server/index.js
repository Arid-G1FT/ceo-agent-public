import path from 'node:path'
import { realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { z } from 'zod'
import { loadCloudProjectClient, runHelper, workbenchPanel } from './client.js'

const provider = z.enum(['fake', 'kimi']).default('fake')
  .describe('默认 fake，不消耗模型额度；只有用户明确要求真实执行时才选择 kimi')
const projectId = z.string().regex(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/).describe('项目 UUID')
const projectTarget = z.enum(['local', 'cloud']).default('local')
  .describe('默认本机。云端项目选 cloud，机主在云工作台授权。')
const projectTools = [
  ['subscribe_events', 'subscribe-events', '按游标读取项目事件；调用者可用 next_cursor 继续。'],
  ['get_handoff', 'get-handoff', '读取项目已有交接包。'],
  ['pause_project', 'pause-project', '请求暂停项目，云端每次均需机主确认。'],
  ['resume_project', 'resume-project', '请求恢复项目，云端每次均需机主确认。'],
]
const definitions = [
  ['ceo_agent_status', '查看本机 CEO Agent 服务、系统和 Provider 状态。', {}, () => ['status']],
  ['ceo_agent_projects', '列出 CEO Agent 中的项目。', {}, () => ['projects']],
  ['ceo_agent_create_project', '创建 CEO Agent 项目；只创建项目，不自动执行。', {
    title: z.string().describe('项目标题'), goal: z.string().describe('可验证的项目目标'),
    constraints: z.string().optional().describe('约束，多个约束用英文逗号分隔'),
    deliverables: z.string().optional().describe('预期交付物，多个交付物用英文逗号分隔'),
  }, args => ['create', '--title', args.title, '--goal', args.goal, '--constraints', args.constraints || '', '--deliverables', args.deliverables || '']],
  ['ceo_agent_plan', '为指定项目生成任务计划，不自动执行。', {
    project_id: z.string(), complex: z.boolean().optional().describe('是否使用复杂任务规划'),
  }, args => ['plan', args.project_id, ...(args.complex ? ['--complex'] : [])]],
  ['ceo_agent_tasks', '列出项目任务、依赖和 Attempt ID，用于核验 DONE 与下游解锁。', {
    project_id: z.string(),
  }, args => ['tasks', args.project_id]],
  ['ceo_agent_run_task', '执行指定任务。默认 Fake；真实 Kimi 必须由用户明确授权。', {
    task_id: z.string(), provider,
  }, args => ['run', args.task_id, '--provider', args.provider || 'fake'], 135000],
  ['ceo_agent_run_ready', '并发执行所有 READY 且依赖已满足的任务；默认 Fake。', {
    project_id: z.string(), provider,
  }, args => ['run-ready', args.project_id, '--provider', args.provider || 'fake'], 135000],
  ['ceo_agent_attempt', '读取 Attempt、证据和最终评审，核验任务收口依据。', {
    attempt_id: z.string(),
  }, args => ['attempt', args.attempt_id]],
  ['ceo_agent_add_evidence', '把 Artifact 作为证据附加到 Attempt；重复附加会返回已有证据。', {
    attempt_id: z.string(), artifact_id: z.string(), statement: z.string().describe('该证据支持的可核验结论'),
  }, args => ['evidence', args.attempt_id, '--artifact-id', args.artifact_id, '--statement', args.statement]],
  ['ceo_agent_submit_review', '提交不调用模型的 AGENT_SELF_REVIEW；每个 Attempt 只能最终评审一次。结论未经人工抽验。', {
    attempt_id: z.string(), reviewer_id: z.string(),
    evidence_refs: z.string().optional().describe('证据 ID，多个用英文逗号分隔'),
    findings: z.string().optional().describe('JSON 数组字符串；阻塞发现使用 severity=high 或 blocker'),
  }, args => ['review', args.attempt_id, '--reviewer-id', args.reviewer_id, '--evidence-refs', args.evidence_refs || '', '--findings', args.findings || '[]']],
  ['ceo_agent_auto_review', '调用真实 Kimi 独立评审，会消耗模型额度；须已有证据且尚未最终评审。', {
    attempt_id: z.string(),
  }, args => ['auto-review', args.attempt_id], 135000],
  ['ceo_agent_decisions', '查询待审批或历史决策；不会代替用户批准。', {
    project_id: z.string().optional(),
  }, args => ['decisions', ...(args.project_id ? ['--project-id', args.project_id] : [])]],
  ['ceo_agent_artifacts', '列出指定项目的交付物。', {
    project_id: z.string(),
  }, args => ['artifacts', args.project_id]],
  ['ceo_agent_feedback', '记录使用反馈；敏感字段脱敏，状态保持 OPEN。', {
    message: z.string(), project_id: z.string().optional(),
  }, args => ['feedback', '--message', args.message, '--project-id', args.project_id || '']],
]

export function createCeoAgentServer({ v2 = false } = {}) {
  let cloudClient
  const server = new McpServer({ name: 'ceo-agent', version: '0.2.1' }, {
    instructions: v2
      ? '启动本机 CEO Agent 时先调 ceo_agent_status，已知工程号时传 project_id。workbench.status 为 READY 时自动用 open_in_codex(workbench.panel) 展示当前对话右侧工作台，重复启动复用同一网址。侧栏不可用不阻塞内核。V2 先映射 chief-of-staff 会话并恢复必要上下文。简单请求直接回复，复杂目标交 Kernel。使用当前 Codex 模型与原生 Agent 领取 Work Order、提交 Result，并由独立 Reviewer 验收。禁止隐式 Fake/Kimi，原生权限缺口必须声明。所有 AI 结论未经人工抽验。'
      : '先查状态，再创建和规划。执行默认 Fake；真实 Kimi 须用户明确授权。执行后读取 Attempt，附 Evidence，再提交 Review。AI_REVIEWED 未经人工抽验，不得冒充人工通过。',
  })
  const activeDefinitions = [...definitions]
  if (v2) {
    for (const kind of ['coordinator', 'host']) {
      activeDefinitions.push([`ceo_agent_${kind}`, kind === 'coordinator'
        ? '本机 CEO Agent 支持 session/thread/send/respond/memories/correct/briefing。先用 draft-info 核对 Dot 根协调者。明确启动本地项目时用 draft-intake 保存原文，再用 draft-start、draft-take、draft-answer、draft-status，按需会诊，独立审核后下发文本工单。宿主推理，不调用 Kimi。'
        : 'engineering-seat-providers ({}) 只读查正式席位支持，不授予写权。 Read existing project receipts with continuation-preview ({project_id}); read-only, never transfers a seat. V2 宿主团队：declare/team/plan/claim/submit/review/cancel。持租约使用 peers/send/inbox/ack/resolve/consume/workspace。宿主模型执行，Kernel 验收，禁止自评冒充独立评审。', {
        action: z.string(), payload: z.string().default('{}').describe('合同 JSON 对象字符串，见 V2 Skill'),
      }, args => [kind, args.action, '--payload', args.payload || '{}']])
    }
    activeDefinitions.push(['ceo_agent_open_dashboard', '取得项目的短期云工作台链接。机主需在网页认证。', {
      project_id: projectId,
    }, args => ['open-dashboard', args.project_id]])
    for (const [name, action, description] of projectTools) {
      const params = { project_id: projectId, target: projectTarget,
        request_id: projectId.optional().describe('原云端请求编号。查询确认结果时连同原参数填写。') }
      if (action === 'subscribe-events') params.cursor = z.number().int().nonnegative().max(Number.MAX_SAFE_INTEGER).optional()
      activeDefinitions.push([`ceo_agent_${name}`, description, params, args => [action, args.project_id,
        '--target', args.target || 'local', ...(args.cursor === undefined ? [] : ['--cursor', String(args.cursor)])]])
    }
  }
  for (const [name, description, inputSchema, command, timeoutMs = 25000] of activeDefinitions) {
    const startup = v2 && name === 'ceo_agent_status'
    const schema = startup ? { project_id: projectId.optional() } : inputSchema
    server.registerTool(name, { description, inputSchema: schema }, async (args, { signal, sessionId }) => {
      try {
        const longRunning = timeoutMs > 25000
        let value
        if (args.target === 'cloud') {
          cloudClient ??= loadCloudProjectClient()
          const call = await cloudClient
          value = await call({ ...args, action: name.slice('ceo_agent_'.length) }, { signal, session: sessionId })
        } else {
          if (args.request_id) throw new Error('回执编号仅用于查询原云端请求，请指定 target=cloud')
          value = await runHelper(command(args), {
            signal,
            timeoutMs: longRunning ? 130000 : 20000,
            env: longRunning ? { CEO_AGENT_REQUEST_TIMEOUT: '125' } : {},
          })
        }
        if (startup) {
          value.workbench = value.health?.status === 'ok'
            ? await workbenchPanel(args.project_id, process.env.CEO_AGENT_BASE_URL)
            : { status: 'UNAVAILABLE' }
        }
        let message = JSON.stringify(value, null, 2)
        if (name === 'ceo_agent_open_dashboard') {
          message = `[打开云工作台](${value.url})\n机主需在网页认证。链接 ${value.expires_in} 秒内有效。`
        } else if (value.status === 'AWAITING_OWNER' && args.target === 'cloud') {
          message = `[在云工作台核对并确认](${value.url})\n${value.message}\nrequest_id: ${value.request_id}`
        }
        return {
          content: [{ type: 'text', text: message }],
          structuredContent: value,
        }
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        return { content: [{ type: 'text', text: message }], isError: true }
      }
    })
  }
  return server
}

if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  const server = createCeoAgentServer({ v2: process.env.CEO_AGENT_V2 === '1' })
  await server.connect(new StdioServerTransport())
}
