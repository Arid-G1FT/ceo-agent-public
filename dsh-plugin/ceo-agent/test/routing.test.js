import { test } from 'node:test'
import assert from 'node:assert/strict'
import { managedBranches, runtimeInvoker } from '../routing.js'

const A = { provider: 'a', model: 'small' }
const B = { provider: 'b', model: 'large' }
const routes = [A, B]

function setup(register = true) {
  const listeners = {}, calls = [], dispatch = []
  const parent = { id: 'parent', session: { snapshotEvents: () => [
    { type: 'subagent/model-selection-policy', data: { allowedModels: routes } },
  ] } }
  const child = { model: { select(value) { this.value = value } } }
  const ctx = {
    on(event, fn) { listeners[event] = fn },
    agents: { get: () => child },
    subagents: {
      resolveMaxDepth: () => 1,
      async startActivation(spec) { dispatch.push(spec); return { childId: spec.childId, result: Promise.resolve({}) } },
    },
    llm: { async resolveCallConfig(value) { return value }, registerAdapter(names, value) { return value } },
  }
  const invoke = async (action, payload) => {
    calls.push({ action, payload })
    if (action === 'declare') return { capability_id: 'bound' }
    if (action === 'claim') return { task_id: payload.task_id, attempt_id: 'work', identity: payload.identity,
      lease_id: 'lease', fencing_token: 'fence', charter: { sha256: 'pinned' },
      task_input: { routing_policy: { routes, mode: 'METERED' } } }
    if (action === 'route-status') return { policy: { routes } }
    if (action === 'route-reserve') return { dispatch: true, mode: 'METERED' }
    if (action === 'route-settle') return { status: payload.outcome }
  }
  const branches = managedBranches(ctx, invoke)
  if (register) branches.register(['a', 'b'], { prepareCall() {} })
  return { branches, calls, parent, listeners, dispatch, child }
}

test('active DSH selection must pass the parent session policy before any dispatch', async () => {
  const { branches, calls, parent, dispatch } = setup()
  await assert.rejects(branches.start(parent, { task_id: 'task', route: { ...A, provider: 'no' } }))
  assert.equal(calls.length + dispatch.length, 0)
})

test('only an explicitly registered adapter can start a managed child', async () => {
  const { branches, calls, parent, dispatch } = setup(false)
  assert.throws(() => branches.register(['a'], { prepareCall() {} }, { offline: 'false' }), /adapter/)
  await assert.rejects(branches.start(parent, { task_id: 'task', route: A }), /registered/)
  assert.equal(calls.length + dispatch.length, 0)
})

test('host receipt transport has no generic mutation path and refuses external endpoints', () => {
  assert.throws(() => runtimeInvoker(() => {}, {}), /loopback/)
  assert.throws(() => runtimeInvoker(() => {}, {
    CEO_AGENT_BASE_URL: 'https://example.invalid', CEO_AGENT_DSH_HOST_PROOF: 'x'.repeat(40),
  }), /loopback/)
})

test('prepared request, switch and stream receipt remain tied to the same child', async () => {
  const { branches, calls, parent, dispatch, listeners, child } = setup()
  const handle = await branches.start(parent, { task_id: 'task', route: A })
  const id = handle.childId
  assert.equal(calls.find(c => c.action === 'claim').payload.adapter_mode, 'METERED')
  assert.equal(dispatch[0].childId, id)
  assert.deepEqual(dispatch[0].agentOptions, A)
  await listeners['agent/request']({ agent: { id }, turn: 1, step: 1 }, async () => A)
  await branches.select(parent, { child_id: id, route: B })
  assert.deepEqual(child.model.value, B)
  const chunks = async function* () {
    assert.equal(calls.at(-1).action, 'route-reserve')
    yield { type: 'usage', usage: { inputTokens: 5, outputTokens: 3, cacheReadTokens: 2, totalTokens: 10 } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
  const adapter = branches.register(['a'], {
    async prepareCall() { return { model: { provider: A.provider, id: A.model }, stream: chunks } },
  })
  const call = await adapter.prepareCall(A.provider, A.model)
  for await (const _ of listeners['llm/stream']({ sessionId: id, ...A }, () => call.stream({ sessionId: id }))) { /* consume */ }
  const report = calls.at(-1)
  assert.equal(report.action, 'route-settle')
  assert.deepEqual(report.payload.actual, A)
  assert.equal(report.payload.observation, 'DSH_ADAPTER')
  assert.equal(report.payload.usage.input_tokens, 7)
  assert.equal(report.payload.identity.provider_session_id, id)
  await assert.rejects(branches.select({ ...parent, id: 'stranger' }, { child_id: id, route: A }))
  await assert.rejects(async () => {
    for await (const _ of listeners['llm/stream']({ sessionId: id, ...A }, chunks)) { /* no preparation */ }
  })
})

test('a stream without an observed adapter never becomes an actual route', async () => {
  const { branches, calls, parent, listeners } = setup()
  const { childId: id } = await branches.start(parent, { task_id: 'task', route: A })
  await listeners['agent/request']({ agent: { id }, turn: 1, step: 1 }, async () => A)
  const chunks = async function* () { yield { type: 'finish', reason: { kind: 'stop' } } }
  for await (const _ of listeners['llm/stream']({ sessionId: id, ...A }, chunks)) { /* consume */ }
  assert.equal(calls.at(-1).payload.actual, null)
  assert.equal(calls.at(-1).payload.observation, 'UNAVAILABLE')
})
