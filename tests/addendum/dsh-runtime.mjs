// Invoked by dsh_probe.py. Actual desktop runtime with offline adapters and fresh session storage.
import assert from 'node:assert/strict'
import { writeFileSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'
import { apply } from '../../dsh-plugin/ceo-agent/index.js'

const rootPath = join(process.resourcesPath, 'app.asar', 'dsh')
const req = createRequire(join(rootPath, 'package.json'))
const sdk = name => import(pathToFileURL(req.resolve('@deepseek-ai/dsh-' + name)).href)
const { Context } = await import(pathToFileURL(req.resolve('@deepseek-ai/cordis')).href)
const ctx = new Context()
const settings = {
  'working-directory': { defaultDirectory: process.cwd() },
  'session-persistence-jsonl': { root: join(process.cwd(), 'sessions') },
  'subagent-spawn-in-process': { providerName: 'spawn' },
  'session-query-sqlite': { path: join(process.cwd(), 'search.db') },
}
for (const name of [
  'session-projection', 'session', 'agent', 'llm', 'system-prompt', 'tools', 'tool-executor-native',
  'agent-loop', 'fs-local', 'working-directory', 'session-persistence-jsonl', 'subagent',
  'subagent-spawn-in-process', 'session-query-sqlite',
]) {
  const plugin = await sdk(name)
  await ctx.plugin(plugin.default || plugin, settings[name] ?? {})
}
const { LlmAdapter } = await sdk('llm')
const ready = Promise.withResolvers()
const release = Promise.withResolvers()
const observed = []
let failed = false
let retries = 0
class Local extends LlmAdapter {
  async *stream({ provider, model, sessionId }) {
    observed.push({ provider, model, sessionId })
    if (observed.length === 2) ready.resolve()
    await release.promise
    if (!failed && provider === 'alpha' && sessionId.startsWith('ceo-managed-')) {
      failed = true
      throw new Error('simulated transient provider failure')
    }
    const text = 'OK'
    yield { type: 'block-start', index: 0, blockType: 'text' }
    yield { type: 'text-delta', index: 0, text }
    yield { type: 'block-end', index: 0, block: { type: 'text', text } }
    yield { type: 'usage', usage: { inputTokens: 14, outputTokens: 1, totalTokens: 15 } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
}
// Observe the actual tool registration and SDK handles while delegating to the installed services.
let host
const active = new Map()
apply({
  on: ctx.on.bind(ctx), agents: ctx.agents, llm: ctx.llm,
  tools: { register(tool) {
    if (tool.name === 'ceo_agent_host') host = tool
    return ctx.tools.register(tool)
  } },
  subagents: {
    resolveMaxDepth: () => ctx.subagents.resolveMaxDepth(),
    async startActivation(spec) {
      const handle = await ctx.subagents.startActivation(spec)
      active.set(handle.childId, handle)
      return handle
    },
  },
}, { managedRoutes: true, managedAdapters: ['alpha', 'beta'].map(name => ({
  providers: [name], adapter: new Local(), offline: true,
})) })
assert.ok(host)
const A = { provider: 'alpha', model: 'small' }
const B = { provider: 'beta', model: 'large' }
const C = { provider: 'beta', model: 'fast' }
const root = await ctx.agents.create({ sessionId: crypto.randomUUID(), agentOptions: A })
const parent = root.agent
ctx.on('agent/error', meta => console.log('agent-error', meta.error))
ctx.on('agent/request-error', async (meta, next) => {
  if (meta.provider === 'alpha' && failed && !retries) {
    retries++
    return { kind: 'retry' }
  }
  return next()
})
const signal = AbortSignal.timeout(20000)
parent.session.append('subagent/model-selection-policy', { allowedModels: [A, B, C] })
const [taskA, taskB] = process.argv.slice(2)
function action(name, payload) {
  return host.execute({ action: 'branch-' + name, payload: JSON.stringify(payload) }, { agent: parent, signal })
}
async function start(task_id, route) {
  const result = await action('start', { task_id, route })
  assert.equal(result.status, 'ADMITTED')
  return active.get(result.child_id)
}
await assert.rejects(start(taskA, { provider: 'illegal', model: 'no' }))
assert.equal(observed.length, 0)
const [one, two] = await Promise.all([
  start(taskA, A), start(taskB, B),
])
await Promise.race([ready.promise, delay(5000, null, { ref: false }).then(() => {
  throw new Error('two overlapping requests required')
})])
const first = ctx.agents.get(one.childId)
assert.equal(first.model.current().model, A.model)
await action('select', { child_id: one.childId, route: C })
assert.equal(first.model.current().model, C.model)
assert.equal(ctx.agents.get(two.childId).model.current().model, B.model)
assert.equal(parent.model.current().model, A.model)
release.resolve()
for (const handle of [one, two]) {
  const res = await handle.result
  assert.equal(res.stopReason, 'completed')
  await handle.dispose()
}
assert.equal(retries, 1)
assert.ok(!ctx.agents.get(one.childId))
await assert.rejects(action('reattach', { child_id: one.childId, task_id: taskB, initial_route: A }))
await action('reattach', { child_id: one.childId, task_id: taskA, initial_route: A })
await ctx.subagents.sendMessage(parent, one.childId, [{ type: 'text', text: 'Continue after cold resume.' }], { signal })
let status
for (let i = 0; i < 30; i++) {
  status = await action('status', { child_id: one.childId })
  if (status.calls.length === 3 && status.calls[2].status === 'SUCCESS') break
  await delay(100)
}
assert.deepEqual(status.calls.map(c => c.actual), [A, A, C])
assert.deepEqual(status.calls.map(c => c.status), ['FAILED', 'SUCCESS', 'SUCCESS'])
assert.equal(observed.filter(r => r.sessionId === two.childId).length, 1)
assert.equal(parent.model.current().model, A.model)
const installed = JSON.parse(readFileSync(join(rootPath, 'node_modules',
  '@deepseek-ai', 'dsh-agent', 'package.json'), 'utf8')).version
writeFileSync('dispatch.json', JSON.stringify({ runtime: installed, source: 'DSH offline fixtures',
  parent: parent.id, childA: one.childId, childB: two.childId, retries,
  dispatch: observed.filter(r => r.sessionId !== parent.id) }))
await root.dispose()
await ctx.fiber.dispose()
