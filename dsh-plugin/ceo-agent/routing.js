/** Opt-in local DSH branch owner. This middleware never rewrites the parent route. */
import { createHash, randomUUID } from 'node:crypto'

const prefix = 'ceo-managed-'
const same = (x, y) => x?.provider === y.provider && x.model === y.model
const pair = ({ provider, model }) => ({ provider, model })
const lease = ({ attempt_id, identity, lease_id, fencing_token }) => ({ attempt_id, identity, lease_id, fencing_token })
const claimKey = (parent, id) => createHash('sha256').update(JSON.stringify([parent.id, id])).digest('hex')

export function runtimeInvoker(runHelper, env = process.env) {
  const proof = env.CEO_AGENT_DSH_HOST_PROOF
  const base = new URL(env.CEO_AGENT_BASE_URL || 'http://127.0.0.1:8000')
  if (base.protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(base.hostname) ||
      base.username || base.password || base.search || base.hash || base.pathname !== '/' || !(proof?.length >= 32)) {
    throw new Error('managed routing requires an isolated loopback Kernel and host proof')
  }
  return async (action, payload) => {
    if (!['route-reserve', 'route-settle'].includes(action)) {
      return runHelper(['host', action, '--payload', JSON.stringify(payload)])
    }
    const { attempt_id, ...body } = payload
    if (!/^[a-zA-Z0-9_-]+$/.test(attempt_id)) throw new Error('invalid attempt')
    const url = new URL('/api/v2/host/attempts/' + attempt_id + '/' + action, base)
    const res = await fetch(url, { method: 'POST', redirect: 'error', signal: AbortSignal.timeout(15000),
      headers: { 'Content-Type': 'application/json', 'X-CEO-DSH-Proof': proof }, body: JSON.stringify(body) })
    if (!res.ok) throw new Error('managed DSH admission or settlement denied (' + res.status + ')')
    return res.json()
  }
}

function permitted(parent, route) {
  const policy = parent.session.snapshotEvents().find(e => e.type === 'subagent/model-selection-policy')
  const routes = policy ? policy.data.allowedModels : [parent.session.requestHeader()?.config ?? parent.options]
  if (!route?.provider || !route.model || !routes.some(r => same(r, route))) throw new Error('outside parent session route policy')
}

function usageOf(chunk, id) {
  if (chunk && [chunk.inputTokens, chunk.outputTokens].every(v => Number.isSafeInteger(v) && v >= 0)) {
    const input = chunk.inputTokens + (chunk.cacheReadTokens ?? 0) + (chunk.cacheWriteTokens ?? 0)
    const total = chunk.totalTokens ?? input + chunk.outputTokens
    if (Number.isSafeInteger(total) && total >= chunk.outputTokens && total >= input + chunk.outputTokens) {
      return { status: 'OBSERVED', input_tokens: total - chunk.outputTokens, output_tokens: chunk.outputTokens,
        source_ref: 'dsh:llm/stream:usage:' + id }
    }
  }
  return { status: 'UNAVAILABLE' }
}

export function managedBranches(ctx, invoke) {
  const bound = new Map()
  const preparation = new Map()
  const pending = new Map()
  const providers = new Map()

  function requireProvider(route, mode) {
    const expected = providers.get(route.provider)
    if (!expected || (mode && expected !== mode)) throw new Error('no registered adapter for this budget mode')
  }

  // Only an operator-registered adapter may attest an actual dispatch. Request metadata is not an observation.
  function instrument(adapter, { offline = false } = {}) {
    return new Proxy(adapter, {
      get(target, name) {
        if (name !== 'prepareCall') {
          const value = Reflect.get(target, name, target)
          return typeof value === 'function' ? value.bind(target) : value
        }
        return async (...args) => {
          const prepared = await target.prepareCall(...args)
          return { ...prepared, stream(options) {
            if (options.sessionId?.startsWith(prefix)) {
              const entry = pending.get(options.sessionId)
              if (!entry || entry.actual) throw new Error('missing or reused reservation')
              if (entry.mode !== (offline ? 'OFFLINE' : 'METERED')) throw new Error('wrong adapter budget mode')
              const actual = { provider: prepared.model.provider, model: prepared.model.id }
              entry.actual = actual
              if (!same(actual, entry.route)) throw new Error('adapter route changed after admission')
            }
            return prepared.stream(options)
          } }
        }
      },
    })
  }

  function owned(parent, id) {
    const record = bound.get(id)
    if (!record || parent.id !== record.parentId) throw new Error('only the owning parent can manage this child')
    return record
  }

  ctx.on('agent/request', async ({ agent, turn, step }, next) => {
    if (!agent.id.startsWith(prefix)) return next()
    if (!bound.has(agent.id)) throw new Error('managed child needs lease reattachment')
    const config = await next()
    preparation.set(agent.id, { turn, step, route: pair(config) })
    return config
  })

  async function* account(request, next) {
    const id = request.sessionId
    const record = bound.get(id)
    const prepared = preparation.get(id)
    preparation.delete(id)
    if (!record || !prepared || !same(prepared.route, request)) throw new Error('unbound or changed prepared request')
    requireProvider(request, record.order.task_input.routing_policy.mode)
    const call_id = randomUUID()
    const identity = lease(record.order)
    const admission = await invoke('route-reserve', { ...identity, ...prepared, session_id: id, call_id })
    if (!admission.dispatch) throw new Error('request already admitted; reconcile before retry')
    let usage, finish
    const entry = { route: prepared.route, actual: null, mode: admission.mode }
    pending.set(id, entry)
    try {
      for await (const chunk of next()) {
        if (chunk.type === 'usage') usage = chunk.usage
        if (chunk.type === 'finish') {
          finish = chunk
          break
        }
        yield chunk
      }
    } finally {
      pending.delete(id)
      const kind = finish?.reason?.kind
      const outcome = request.signal?.aborted || kind === 'aborted' ? 'ABORTED'
        : (!kind || kind === 'error' ? 'FAILED' : 'SUCCESS')
      const receipt = await invoke('route-settle', {
        ...identity, call_id, outcome, actual: entry.actual,
        usage: usageOf(usage, call_id), observation: entry.actual ? 'DSH_ADAPTER' : 'UNAVAILABLE',
      })
      if (receipt.status !== outcome) throw new Error('unverified dispatch, mismatch or budget breach')
    }
    if (finish) yield finish
  }
  ctx.on('llm/stream', (request, next) => request.sessionId?.startsWith(prefix) ? account(request, next) : next())

  async function bind(parent, task_id, id, route) {
    permitted(parent, route)
    requireProvider(route)
    const prior = bound.get(id)
    if (prior && (prior.order.task_id !== task_id || prior.parentId !== parent.id)) {
      throw new Error('session already belongs to another task or parent')
    }
    const identity = { harness: 'dsh', provider_session_id: id, agent_id: id }
    const cap = await invoke('declare', { identity, model: route.model, tools: ['files', 'text'],
      workspace: 'dsh-spawn', sessions: 'SUPPORTED', subagents: 'SUPPORTED', cancel: 'COOPERATIVE',
      resume: 'CONTEXT_RESTORE', events: 'PARTIAL', permission_coverage: 'PARTIAL',
      permission_gaps: ['NATIVE_UNGOVERNED'], source_refs: ['dsh:subagents.startActivation', 'dsh:llm/stream'] })
    const order = await invoke('claim', { task_id, identity, capability_id: cap.capability_id,
      idempotency_key: claimKey(parent, id), managed_route: pair(route), adapter_mode: providers.get(route.provider) })
    if (order.task_id !== task_id || order.identity.provider_session_id !== id ||
        !order.task_input.routing_policy?.routes.some(r => same(r, route))) {
      throw new Error('lease or route mismatch')
    }
    requireProvider(route, order.task_input.routing_policy.mode)
    bound.set(id, { order, parentId: parent.id })
    return order
  }

  return {
    register(names, adapter, { offline = false } = {}) {
      if (typeof offline !== 'boolean' || !Array.isArray(names) || !names.length || typeof adapter?.prepareCall !== 'function') {
        throw new Error('managed provider registration requires an adapter')
      }
      const handle = ctx.llm.registerAdapter(names, instrument(adapter, { offline }))
      for (const name of names) providers.set(name, offline ? 'OFFLINE' : 'METERED')
      return handle
    },
    async start(parent, { task_id, route }, signal) {
      permitted(parent, route)
      requireProvider(route)
      const maxDepth = ctx.subagents.resolveMaxDepth()
      if (maxDepth === 0) throw new Error('subagent delegation disabled')
      const childId = prefix + randomUUID()
      const order = await bind(parent, task_id, childId, route)
      try {
        await ctx.llm.resolveCallConfig(pair(route), signal)
        const activation = await ctx.subagents.startActivation({
          parent, childId, provider: 'spawn', label: order.task_input.title ?? task_id, signal, delivery: 'caller',
          prompt: [{ type: 'text', text: 'Use ceo_agent_host action=branch-order for the leased task. ' +
            'Follow the charter. Submit your own result. Task: ' + JSON.stringify(order.task_input) }],
          agentOptions: pair(route), ...(maxDepth === undefined ? {} : { maxDepth }),
        })
        if (activation.childId !== childId) throw new Error('unexpected native child identity')
        return activation
      } catch (error) {
        // No automatic redispatch on an ambiguous admission. Keep the order for operator inspection.
        throw new Error('activation unavailable; reconcile attempt ' + order.attempt_id, { cause: error })
      }
    },
    async reattach(parent, { child_id, task_id, initial_route }) {
      const catalog = parent.session.snapshotEvents().some(e => e.type === 'subagent/catalog' && e.data.childId === child_id)
      if (!catalog || !child_id.startsWith(prefix)) throw new Error('not an owned session')
      const order = await bind(parent, task_id, child_id, initial_route)
      return { child_id, attempt_id: order.attempt_id }
    },
    async select(parent, { child_id, route }, signal) {
      const { order } = owned(parent, child_id)
      permitted(parent, route)
      requireProvider(route, order.task_input.routing_policy.mode)
      const { policy } = await invoke('route-status', lease(order))
      if (!policy.routes.some(r => same(r, route))) throw new Error('route outside work order')
      await ctx.llm.resolveCallConfig(pair(route), signal)
      const child = ctx.agents.get(child_id)
      if (typeof child?.model?.select !== 'function') throw new Error('local child must be live to select a model')
      await child.model.select(pair(route))
      return { child_id, selection: pair(route), effective: 'next unprepared step' }
    },
    order(agent) {
      const record = bound.get(agent.id)
      if (!record) throw new Error('agent does not own a managed order')
      return record.order
    },
    async status(parent, { child_id }) {
      return invoke('route-status', lease(owned(parent, child_id).order))
    },
  }
}
