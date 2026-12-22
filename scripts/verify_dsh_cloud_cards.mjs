import { writeFile } from 'node:fs/promises'
import { registerHooks } from 'node:module'
import { Socket } from 'node:net'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const builtIn = process.env.DSH_VERIFY_BUILTIN
const state = process.env.DSH_VERIFY_STATE
const projectId = process.env.DSH_VERIFY_PROJECT

// Resolve the staged plugin's host import against the installed DSH SDK.
const tools = pathToFileURL(join(builtIn, 'dsh-tools', 'lib', 'index.js')).href
registerHooks({ resolve(specifier, context, next) {
  if (specifier === '@deepseek-ai/dsh-tools' && context.parentURL?.includes('/node_modules/dsh-ceo-agent/')) {
    return next(tools, context)
  }
  return next(specifier, context)
} })

const connect = Socket.prototype.connect
Socket.prototype.connect = function (...args) {
  const options = Array.isArray(args[0]) ? args[0][0] : args[0]
  const host = typeof options === 'number' ? args[1] : options?.host
  if (typeof options === 'string' || options?.path || (host && !['127.0.0.1', '::1', 'localhost'].includes(host))) {
    throw new Error('DSH card verification only permits loopback connections')
  }
  return connect.apply(this, args)
}

export const name = 'ceo-agent-isolated-card-probe'
export const inject = ['tools', 'agents', 'workspaceRegistry', 'sessionController', 'webServer']

export async function apply(ctx) {
  const { NativeToolExecutor } = await import(pathToFileURL(join(builtIn, 'dsh-tool-executor-native', 'lib', 'index.js')).href)
  const workspace = await ctx.workspaceRegistry.create(join(state, 'workspace'), 'CEO Agent 卡片验收')
  const sessionId = 'ceo-agent-card-check'
  await ctx.sessionController.create({ sessionId, workspaceId: workspace.id })
  const agent = ctx.agents.get(sessionId)
  await ctx.sessionController.rename({ sessionId, title: '审批、决策与交付' })
  const calls = [
    ['host', { action: 'kickoff-report', payload: JSON.stringify({ project_id: projectId }) }],
    ['decisions', { project_id: projectId }],
    ['artifacts', { project_id: projectId }],
  ].map(([key, args]) => ({ type: 'tool-call', id: `ceo-card-${key}`, name: `ceo_agent_${key}`, arguments: JSON.stringify(args) }))
  const step = { turn: 1, step: 1 }
  agent.session.append('turn/start', { turn: step.turn })
  agent.session.append('step/start', step)
  const { results } = await new NativeToolExecutor(ctx).execute({
    calls, agent, signal: AbortSignal.timeout(35000), log: step,
  })
  agent.session.append('step/end', step)
  agent.session.append('turn/end', { turn: step.turn, reason: { kind: 'completed' } })
  if (results.length !== calls.length || results.some(item => item.result.isError)) {
    throw new Error(`Native card calls failed: ${JSON.stringify(results)}`)
  }
  await writeFile(join(state, 'native-result.json'), JSON.stringify({ dsh: `${ctx.webServer.getOrigin()}/`, sessionId, projectId,
    calls: results.map(({ callId, result }) => ({ callId, meta: result.meta })),
    events: agent.session.snapshotEvents().map(event => event.type),
  }, null, 2) + '\n', { flag: 'wx' })
}
