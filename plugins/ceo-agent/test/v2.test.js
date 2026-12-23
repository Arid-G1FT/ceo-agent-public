import test from 'node:test'
import assert from 'node:assert/strict'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { createCeoAgentServer } from '../server/index.js'
import { workbenchPanel } from '../server/client.js'

test('v2 opt-in retains fourteen legacy tools and adds native coordinator and host tools', async () => {
  const server = createCeoAgentServer({ v2: true })
  const client = new Client({ name: 'v2-test', version: '1' })
  const [a, b] = InMemoryTransport.createLinkedPair()
  try {
    await server.connect(a)
    await client.connect(b)
    const { tools } = await client.listTools()
    assert.equal(tools.length, 21)
    assert.ok(tools.find(tool => tool.name === 'ceo_agent_status').inputSchema.properties.project_id)
    assert.match(client.getInstructions(), /open_in_codex/)
    assert.ok(tools.find(tool => tool.name === 'ceo_agent_coordinator'))
    assert.match(tools.find(tool => tool.name === 'ceo_agent_coordinator').description, /draft-info.*Dot.*draft-intake/)
    assert.match(tools.find(tool => tool.name === 'ceo_agent_coordinator').description, /draft-start.*draft-take.*draft-answer.*draft-status/)
    assert.ok(tools.find(tool => tool.name === 'ceo_agent_host'))
    for (const name of ['open_dashboard', 'subscribe_events', 'get_handoff', 'pause_project', 'resume_project']) {
      assert.ok(tools.find(tool => tool.name === `ceo_agent_${name}`))
    }
  } finally {
    await client.close()
    await server.close()
  }
})

const id = '33333333-3333-4333-8333-333333333333'
const build = 'f'.repeat(40)
const ready = { service: 'ceo-agent-kernel', instance: id, build, backend: 'sqlite' }

for (const scenario of ['ok', 'mismatch', 'wrong-app', 'spa', 'other-project', 'redirect', 'missing', 'offline']) {
  test('the host receives a local panel only for a paired release · ' + scenario, async () => {
    const calls = []
    const fake = async (url, opts) => {
      calls.push(url)
      assert.equal(opts.redirect, 'error')
      assert.equal(opts.headers['X-Workbench-View'], 'read')
      assert.equal(opts.method, 'GET')
      if (scenario === 'offline') throw new Error('offline')
      if (scenario === 'spa') return new Response('<!doctype html>')
      if (scenario === 'redirect') return Response.redirect('https://example.invalid/')
      if (url.includes('/workspace/display')) {
        const tag = scenario === 'wrong-app' ? 'unknown' : build + '/' + id
        return new Response('<head><meta name="kernel-release" content="' + tag + '"></head>',
          { headers: { 'Content-Type': 'text/html' } })
      }
      if (url.includes('/projects/')) {
        if (scenario === 'missing') return new Response('', {status: 404})
        return Response.json({ project_id: scenario === 'other-project' ? 'no' : id })
      }
      return Response.json(scenario === 'mismatch' && url.includes(':8000') ? {...ready, instance: 'wrong'} : ready)
    }
    const check = () => workbenchPanel(id, 'http://127.0.0.1:8000', fake)
    const result = await check()
    if (scenario === 'ok') {
      assert.deepEqual(result, { status: 'READY', build, instance: id,
        panel: { placement: 'right', target: { type: 'browser', url: 'http://127.0.0.1:7100/workspace/display?project=' + id } } })
      assert.deepEqual(await check(), result)
      assert.ok(calls.some(p => p.includes(':8000')) && calls.some(p => p.includes(':7100')))
    } else {
      assert.equal(result.status, 'UNAVAILABLE')
      assert.equal(result.panel, undefined)
    }
    assert.ok(calls.length > 0 && calls.every(p => /^http:\/\/127\.0\.0\.1:(7100|8000)\//.test(p)))
  })
}

test('never turn user or returned data into a navigation origin', async () => {
  let calls = 0
  const refuse = () => { calls++ }
  for (const pair of [['../bad', 'http://127.0.0.1:8000'], [id, 'https://example.invalid'], [id, 'http://localhost:9012']]) {
    assert.equal((await workbenchPanel(...pair, refuse)).status, 'UNAVAILABLE')
  }
  assert.equal(calls, 0)
})

test('normal startup without a project pairs the canonical display without creating records', async () => {
  const calls = []
  const result = await workbenchPanel(undefined, 'http://127.0.0.1:8000', async (url, options) => {
    calls.push(url)
    assert.equal(options.method, 'GET')
    assert.equal(options.redirect, 'error')
    if (url.endsWith('/workspace/display')) {
      return new Response('<meta name="kernel-release" content="' + build + '/' + id + '">', {
        headers: { 'Content-Type': 'text/html' },
      })
    }
    return Response.json(ready)
  })
  assert.equal(result.status, 'READY')
  assert.equal(result.panel.target.url, 'http://127.0.0.1:7100/workspace/display')
  assert.equal(calls.length, 3)
  assert.ok(calls.every(url => !url.includes('/projects/') && !url.includes('/chat')))
})
