import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { randomUUID } from 'node:crypto'
import test from 'node:test'
import { Context } from '@deepseek-ai/cordis'
import { apply } from '../index.js'

const original = '第 1 行原版  \r\n<b>正文</b>\n'
const proof = '4'.repeat(64)
const selection = { project_id: randomUUID(), task_id: randomUUID(), artifact_id: randomUUID(), version: '1' }
const action = 'chat-final'
const params = (extra = {}) => ({ action, payload: JSON.stringify({ ...selection, ...extra }) })

async function setup(t) {
  const ctx = new Context()
  const root = { id: randomUUID() }
  root.session = { id: root.id }
  const agents = new Map([[root.id, root]])
  const calls = [], tools = [], descriptors = []
  const control = { decline: false }
  const server = createServer(async (req, res) => {
    assert.equal(req.method, 'POST')
    assert.equal(req.url, '/api/v2/host/projects/' + selection.project_id + '/chat-final')
    let data = ''
    for await (const chunk of req) data += chunk
    const input = JSON.parse(data)
    calls.push(input)
    if (input.show) {
      assert.deepEqual(input.show, { code: 'C4381DE2', proof })
      control.beforeReply?.()
      if (control.decline) {
        res.writeHead(403)
        return res.end(JSON.stringify({ detail: original }))
      }
      return res.end(JSON.stringify({ proof: control.altered ? '0'.repeat(64) : proof, content: original }))
    }
    res.end(JSON.stringify({ task: '出发提醒', project: '参观', name: '同名.txt', version: '1', proof }))
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const old = process.env.CEO_AGENT_BASE_URL
  process.env.CEO_AGENT_BASE_URL = 'http://127.0.0.1:' + server.address().port
  t.after(async () => {
    if (old === undefined) delete process.env.CEO_AGENT_BASE_URL
    else process.env.CEO_AGENT_BASE_URL = old
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  })
  ctx.provide('tools', { register: t => tools.push(t) })
  ctx.provide('typert', { register: record => descriptors.push(...record.invocations) })
  ctx.provide('agents', { get: id => agents.get(id) })
  ctx.provide('subagents', { rootOf: () => root })
  apply(ctx)
  const tool = tools.find(t => t.name === 'ceo_agent_host')
  const invoke = (args = params(), agent = root) =>
    tool.execute(args, { agent, callId: randomUUID(), signal: new AbortController().signal })
  function show(offer, id = root.id, kind = 'owner') {
    const invocation = { peer: { principal: { kind } }, signal: new AbortController().signal }
    return ctx.extend({ invocation }).get('ceoChatFinal').show(id, offer, 'C4381DE2')
  }
  return { agents, root, tool, calls, control, descriptors, invoke, show }
}

test('only the registered root may prepare a display, never a model approval or body', async t => {
  const { root, tool, descriptors, invoke, calls, show } = await setup(t)
  assert.deepEqual(descriptors.map(d => d.namespace + '/' + d.method), ['ceoChatFinal/show'])
  for (const extra of [{ approved: true }, { show: {} }, { identity: {} }, { version: 1 },
    { task_id: '../another' }, { artifact_id: 'all' }, { project_id: '/elsewhere' }]) {
    await assert.rejects(invoke(params(extra)))
  }
  await assert.rejects(invoke(params(), { ...root }))
  await assert.rejects(invoke(params(), { id: 'ceo-l1-child' }))
  assert.equal(calls.length, 0)
  const args = params()
  const value = await invoke(args)
  const meta = tool.output.presentationMeta(args, value)
  assert.equal(value.status, 'AWAITING_OWNER')
  assert.equal(meta.final.name, '同名.txt')
  assert.equal(meta.final.artifact_id, selection.artifact_id)
  assert.equal(meta.final.task, '出发提醒')
  assert.equal(meta.final.version, '1')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].identity.provider_session_id, root.id)
  assert.equal(calls[0].show, undefined)
  assert.ok(!JSON.stringify([value, meta]).includes(proof))
  assert.ok(!JSON.stringify([value, meta]).includes('第 1 行原版'))
  await assert.rejects(show(meta.final.offer, 'fork'))
  await assert.rejects(show(meta.final.offer, root.id, 'guest'))
  assert.equal(calls.length, 1)
  assert.equal(await show(meta.final.offer), original)
  await assert.rejects(show(meta.final.offer))
  assert.equal(calls.length, 2)
})

test('a declined, changed, detached or already opened display cannot be replayed', async t => {
  const { tool, invoke, calls, show, control, agents, root } = await setup(t)
  async function prepare() {
    const args = params()
    return tool.output.presentationMeta(args, await invoke(args)).final.offer
  }
  const first = await prepare()
  control.decline = true
  await assert.rejects(show(first), error => !String(error).includes('正文'))
  await assert.rejects(show(first))
  assert.equal(calls.length, 2)
  control.decline = false
  control.altered = true
  await assert.rejects(show(await prepare()))
  control.altered = false
  const ok = await prepare()
  const answers = await Promise.allSettled([show(ok), show(ok)])
  assert.deepEqual(answers.map(a => a.status).sort(), ['fulfilled', 'rejected'])
  assert.equal(calls.length, 6)
  control.beforeReply = () => agents.set(root.id, { ...root })
  await assert.rejects(show(await prepare()))
  assert.equal(calls.length, 8)
})

test('an expired card is refused even if its cleanup callback has not run yet', async t => {
  const { invoke, show, calls } = await setup(t)
  let now = Date.now()
  t.mock.method(Date, 'now', () => now)
  const { offer } = (await invoke()).final
  now += 5 * 60_000
  await assert.rejects(show(offer))
  assert.equal(calls.length, 1)
  now -= 100
  await assert.rejects(show(offer))
  assert.equal(calls.length, 1)
})
