import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

test('V2 native contracts traverse real MCP stdio and Python without legacy execution', async () => {
  const calls = []
  const api = http.createServer(async (req, res) => {
    let raw = ''; for await (const chunk of req) raw += chunk
    calls.push({ method: req.method, url: req.url, body: raw ? JSON.parse(raw) : {} })
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
    res.end(JSON.stringify({ items: [{ title: '宿主真实合同传输', url: req.url }] }))
  })
  await new Promise(resolve => api.listen(0, '127.0.0.1', resolve))
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
  const client = new Client({ name: 'v2-stdio-contract', version: '1' })
  try {
    const cloudFixture = `globalThis.fetch = async (url, options) => {
      if (url !== 'https://ceo-dashboard.example.invalid/dashboard/api/host/request') throw Error('Unexpected origin')
      const b = JSON.parse(options.body)
      const ticket = b.project_id + '.1893456000.' + 'a'.repeat(32) + '.' + 'b'.repeat(64)
      const link = new URL('/dashboard/?host_request=' + b.request_id + '#ticket=' + ticket, url)
      return Response.json({project_id:b.project_id,request_id:b.request_id,action:b.action,host:b.host,
        status:b.resume ? 'OK' : 'AWAITING_OWNER', url:link.href, result:{project_id:b.project_id,status:'PAUSED'}})
    }`
    await client.connect(new StdioClientTransport({ command: process.execPath,
      args: ['--import', 'data:text/javascript,' + encodeURIComponent(cloudFixture), path.join(root, 'plugins/ceo-agent/server/index.js')],
      env: { ...process.env, CEO_AGENT_V2: '1', CEO_AGENT_HOME: root, CEO_AGENT_PLUGIN_SOURCE: 'codex-plugin', CEO_AGENT_DASHBOARD_ORIGIN: 'https://ceo-dashboard.example.invalid',
        CEO_AGENT_PYTHON: process.env.CEO_AGENT_PYTHON || 'python',
        CEO_AGENT_BASE_URL: `http://127.0.0.1:${api.address().port}` } }))
    assert.equal((await client.listTools()).tools.length, 21)
    for (const [name, action, payload] of [
      ['coordinator', 'session', { harness: 'codex', provider_session_id: 'stdio-contract' }],
      ['coordinator', 'memories', { query: '简体中文' }],
      ['host', 'claim', { task_id: 'task-1', identity: { harness: 'codex' }, idempotency_key: 'claim' }],
      ['host', 'submit', { attempt_id: 'attempt-1', status: 'SUBMITTED', summary: '未经人工抽验' }],
      ['host', 'review', { attempt_id: 'attempt-1', conclusion: 'UNVERIFIED' }],
    ]) {
      const result = await client.callTool({ name: `ceo_agent_${name}`, arguments: { action, payload: JSON.stringify(payload) } })
      assert.notEqual(result.isError, true, JSON.stringify(result))
      assert.equal(result.structuredContent.items[0].title, '宿主真实合同传输')
    }
    const denied = await client.callTool({ name: 'ceo_agent_host', arguments: { action: 'run-kimi', payload: '{}' } })
    assert.equal(denied.isError, true)
    assert.equal(calls.length, 5)
    assert.ok(calls.every(call => call.url.startsWith('/api/v2/')))
    assert.equal(calls[2].url, '/api/v2/host/tasks/task-1/claim')
    assert.equal(calls[4].url, '/api/v2/host/attempts/attempt-1/review')
    for (const verb of ['info', 'intake', 'register', 'start', 'take', 'answer', 'status', 'channel', 'channel-note']) {
      const reply = await client.callTool({ name: 'ceo_agent_coordinator',
        arguments: {action: 'draft-' + verb, payload: JSON.stringify({message_id: '本地需求'})} })
      assert.notEqual(reply.isError, true)
      assert.equal(calls.at(-1).url, '/api/v2/coordinator/drafts/' + verb)
      assert.equal(calls.at(-1).body.message_id, '本地需求')
    }
    const forbidden = await client.callTool({name: 'ceo_agent_coordinator',
      arguments: {action: 'draft-approve', payload: '{}'}})
    assert.equal(forbidden.isError, true)
    assert.equal(calls.length, 14)
    const project_id = '10000000-0000-4000-8000-000000000001'
    for (const name of ['subscribe_events', 'get_handoff', 'pause_project', 'resume_project']) {
      const result = await client.callTool({ name: `ceo_agent_${name}`, arguments: { project_id } })
      assert.notEqual(result.isError, true, JSON.stringify(result))
      assert.equal(result.structuredContent.authority, 'LOCAL_KERNEL')
    }
    const pending = await client.callTool({ name: 'ceo_agent_pause_project', arguments: { project_id, target: 'cloud' } })
    assert.equal(pending.structuredContent.status, 'AWAITING_OWNER')
    assert.match(pending.content[0].text, /工作台/)
    const confirmed = await client.callTool({name:'ceo_agent_pause_project', arguments: {
      project_id, target:'cloud', request_id:pending.structuredContent.request_id,
    }})
    assert.equal(confirmed.structuredContent.result.status, 'PAUSED')
    const invalidLaunch = await client.callTool({ name: 'ceo_agent_open_dashboard', arguments: { project_id: '../../not-a-project' } })
    assert.equal(invalidLaunch.isError, true)
    assert.equal(calls.length, 18)
  } finally {
    await client.close()
    await new Promise(resolve => api.close(resolve))
  }
})
