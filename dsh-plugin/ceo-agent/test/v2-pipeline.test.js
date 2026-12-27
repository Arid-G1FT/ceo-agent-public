import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Context } from '@deepseek-ai/cordis'
import { ToolsService } from '@deepseek-ai/dsh-tools'
import * as nativeExecutor from '@deepseek-ai/dsh-tool-executor-native'
import * as ceoAgent from '../index.js'

test('V2 coordinator and host use the actual Cordis Native tool pipeline', { timeout: 10000 }, async (t) => {
  const calls = []
  const server = http.createServer(async (req, res) => {
    let raw = ''; for await (const chunk of req) raw += chunk
    calls.push({ method: req.method, url: req.url, body: raw ? JSON.parse(raw) : {} })
    if (req.url === '/api/v2/host/capabilities' && calls.at(-1).body.model === 'already-bound') {
      res.writeHead(409, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ detail: 'identity already has another capability declaration' }))
      return
    }
    if (req.url === '/api/v2/host/tasks/not-ready/claim') {
      res.writeHead(409, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ detail: 'native claim blocked' }))
      return
    }
    if (req.url.startsWith('/api/v1/decisions') || req.url.endsWith('/artifacts')) {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify([{ title: '原生合同传输', status: 'APPROVED' }]))
      return
    }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
    res.end(JSON.stringify({ items: [{ title: '原生合同传输', url: req.url }] }))
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
  const names = ['CEO_AGENT_BASE_URL', 'CEO_AGENT_HOME', 'CEO_AGENT_PYTHON', 'CEO_AGENT_DASHBOARD_ORIGIN']
  const previous = names.map(name => process.env[name])
  process.env.CEO_AGENT_BASE_URL = `http://127.0.0.1:${server.address().port}`
  process.env.CEO_AGENT_DASHBOARD_ORIGIN = 'https://ceo-dashboard.example.invalid'
  process.env.CEO_AGENT_HOME = root
  process.env.CEO_AGENT_PYTHON ||= 'python'
  const ctx = new Context()
  try {
    ctx.provide('systemPrompt', { tools: () => {} })
    await ctx.plugin(ToolsService)
    await ctx.plugin(nativeExecutor)
    await ctx.plugin(ceoAgent)
    t.diagnostic('V2 tools registered')
    for (const [kind, action, payload] of [
      ['coordinator', 'session', { harness: 'dsh', provider_session_id: 'native-test' }],
      ['host', 'claim', { task_id: 'task-1', idempotency_key: 'claim' }],
      ['host', 'submit', { attempt_id: 'a1', status: 'SUBMITTED', summary: '中文业务' }],
      ['host', 'review', { attempt_id: 'a1', conclusion: 'UNVERIFIED' }],
      ['host', 'kickoff-report', { project_id: 'p1' }],
    ]) {
      const batch = await ctx.tools.execute({ calls: [{ type: 'tool-call', id: action,
        name: `ceo_agent_${kind}`, arguments: JSON.stringify({ action, payload: JSON.stringify(payload) }) }], signal: new AbortController().signal })
      const result = batch.results[0].result
      assert.equal(result.isError, false, JSON.stringify(result))
      if (action === 'kickoff-report') assert.equal(result.value.local_report_url, process.env.CEO_AGENT_BASE_URL + '/api/v2/host/projects/p1/kickoff-report')
      assert.equal(result.value.items[0].title, '原生合同传输')
      t.diagnostic(`${kind}/${action} passed`)
    }
    const blocked = await ctx.tools.execute({
      calls: [{ type: 'tool-call', id: 'blocked', name: 'ceo_agent_host',
        arguments: JSON.stringify({ action: 'claim', payload: '{"task_id":"not-ready"}' }) }],
      signal: new AbortController().signal,
    })
    assert.equal(blocked.results[0].result.isError, true)
    assert.equal(calls.length, 6)
    assert.ok(calls.every(call => call.url.startsWith('/api/v2/')))
    assert.equal(calls[3].url, '/api/v2/host/attempts/a1/review')
    assert.equal(calls[4].url, '/api/v2/host/projects/p1/kickoff-report?view=metadata')
    const project_id = '10000000-0000-4000-8000-000000000001'
    async function invoke(name, args, agent) {
      const tool = `ceo_agent_${name}`
      const batch = await ctx.tools.execute({ calls: [{ type: 'tool-call', id: name,
        name: tool, arguments: JSON.stringify(args) }], agent, signal: new AbortController().signal })
      return batch.results[0].result
    }
    for (const [name, args] of [
      ['subscribe_events', { project_id, cursor: 7 }], ['get_handoff', { project_id }],
      ['pause_project', { project_id, target: 'local' }], ['resume_project', { project_id }],
    ]) {
      const result = await invoke(name, args)
      assert.equal(result.isError, false, JSON.stringify(result))
      assert.equal(result.value.authority, 'LOCAL_KERNEL')
    }
    const cloudCalls = []
    let firstProof
    t.mock.method(globalThis, 'fetch', async (url, options) => {
      assert.equal(String(url), 'https://ceo-dashboard.example.invalid/dashboard/api/host/request')
      assert.equal(options.method, 'POST')
      const proof = new Headers(options.headers).get('X-CEO-Host-Proof')
      assert.ok(/^[a-f0-9]{64}$/.test(proof))
      firstProof ??= proof
      assert.ok(proof === firstProof)
      const { project_id, action, host, request_id, resume, cursor } = JSON.parse(options.body)
      cloudCalls.push({ project_id, action, host, request_id, resume, cursor })
      const origin = 'https://ceo-dashboard.example.invalid'
      const urlPath = `/dashboard/?host_request=${request_id}#ticket=${project_id}.1893456000.${'a'.repeat(32)}.${'b'.repeat(64)}`
      return new Response(JSON.stringify(resume
        ? { project_id, action, host, request_id, status: 'OK', result: { project_id, status: 'PAUSED' } }
        : { project_id, action, host, request_id, status: 'AWAITING_OWNER', url: origin + urlPath }))
    })
    const detached = await invoke('pause_project', { project_id, target: 'cloud' })
    assert.equal(detached.isError, true)
    assert.match(detached.content[0].text, /会话/)
    assert.equal(cloudCalls.length, 0)

    const agent = { id: 'dsh-cards-test-session' }
    for (const action of ['subscribe_events', 'get_handoff', 'pause_project', 'resume_project']) {
      const args = { project_id, target: 'cloud', ...(action === 'subscribe_events' ? { cursor: 7 } : {}) }
      const cloud = await invoke(action, args, agent)
      assert.equal(cloud.isError, false)
      assert.equal(cloud.value.status, 'AWAITING_OWNER')
      assert.equal(cloud.value.authority, 'CLOUD_KERNEL')
      const seen = cloudCalls.at(-1)
      assert.match(seen.request_id, /^[a-f0-9-]{36}$/)
      assert.deepEqual(seen, { project_id, action, host: 'dsh', request_id: cloud.value.request_id, resume: false, cursor: args.cursor })
    }
    const pauseId = cloudCalls.find(call => call.action === 'pause_project').request_id
    const confirmed = await invoke('pause_project', { project_id, target: 'cloud', request_id: pauseId }, agent)
    assert.equal(confirmed.isError, false)
    assert.equal(confirmed.value.status, 'OK')
    assert.equal(cloudCalls.at(-1).request_id, pauseId)
    assert.equal(cloudCalls.at(-1).resume, true)
    const invalidLaunch = await invoke('open_dashboard', { project_id: '../../not-a-project' })
    assert.equal(invalidLaunch.isError, true)
    const base = `/api/v1/projects/${project_id}`
    assert.deepEqual(calls.slice(6).map(({ method, url }) => [method, url]), [
      ['GET', `${base}/events?cursor=7`], ['GET', `${base}/handoffs`],
      ['POST', `${base}/pause`], ['POST', `${base}/resume`],
    ])
    for (const [name, args, title, detail] of [
      ['host', { action: 'kickoff-report', payload: '{"project_id":"p1"}' }, /审批/, /kickoff-report/],
      ['decisions', { project_id }, /决策/, /待处理 0 项，共 1 项/],
      ['artifacts', { project_id }, /交付/, /已登记 1 项/],
    ]) {
      const result = await invoke(name, args)
      const tool = ctx.tools.get(`ceo_agent_${name}`)
      assert.match(tool.presentCall(args).title, title)
      const view = tool.presentResult(args, result)
      assert.match(view.title, title)
      assert.match(view.content[0].text, detail)
      assert.match(view.content[0].text, /本机 Kernel/)
      assert.equal(result.meta.authority, 'LOCAL_KERNEL')
      if (name !== 'host') {
        assert.deepEqual(result.value, { items: [{ title: '原生合同传输', status: 'APPROVED' }] })
        assert.deepEqual(JSON.parse(result.content[0].text), result.value)
        assert.equal(result.meta.project_id, project_id)
        assert.equal(result.meta.location, process.env.CEO_AGENT_BASE_URL)
        assert.equal(result.meta.detail_url, process.env.CEO_AGENT_BASE_URL + (name === 'decisions'
          ? `/api/v1/decisions?project_id=${project_id}` : `${base}/artifacts`))
      }
    }
    const allDecisions = await invoke('decisions', {})
    assert.equal(allDecisions.isError, false)
    assert.deepEqual(allDecisions.value, { items: [{ title: '原生合同传输', status: 'APPROVED' }] })
    assert.equal(allDecisions.meta.authority, 'LOCAL_KERNEL')
    assert.equal(allDecisions.meta.detail_url, undefined)
    // The native model-facing payload guide makes both previously rejected shapes discoverable.
    const guide = ctx.tools.get('ceo_agent_host').parameters.properties.payload.description
    assert.match(guide, /identity: \{harness, provider_session_id, agent_id\}/)
    assert.match(guide, /findings 是对象数组/)
    assert.match(guide, /GET \/openapi\.json/)
    const nativeIdentity = { harness: 'dsh', provider_session_id: agent.id, agent_id: agent.id }
    const declared = {
      identity: nativeIdentity, model: 'fixture-model',
      sessions: 'SUPPORTED', subagents: 'UNVERIFIED', cancel: 'UNVERIFIED',
      resume: 'UNVERIFIED', events: 'PARTIAL', workspace: 'fixture',
      permission_coverage: 'PARTIAL', permission_gaps: ['NATIVE_UNGOVERNED'],
      source_refs: ['fixture-native-tool'],
    }
    const reviewed = {
      attempt_id: 'a1', identity: nativeIdentity, evidence_refs: ['e1'],
      conclusion: 'PASSED', trace_id: 'review', idempotency_key: 'review',
      findings: [{ severity: 'info', reason: 'fixture proof' }], unverified: [],
    }
    assert.equal((await invoke('host', { action: 'declare', payload: JSON.stringify(declared) }, agent)).isError, false)
    assert.deepEqual(calls.at(-1).body, declared)
    assert.equal((await invoke('host', { action: 'review', payload: JSON.stringify(reviewed) }, agent)).isError, false)
    const { attempt_id, ...reviewBody } = reviewed
    assert.equal(calls.at(-1).url, '/api/v2/host/attempts/' + attempt_id + '/review')
    assert.deepEqual(calls.at(-1).body, reviewBody)

    // The ordinary text shortcut can only describe this live DSH root.
    const root = { ...agent, session: { id: agent.id }, model: { current: () => route } }
    let route = { provider: 'fixture', model: 'text-model' }
    let live = root, parent = root, depth = 1, activations = 0
    const spawn = { name: 'spawn', prepareContinuable: () => { activations++ } }
    let provider = spawn
    const service = { rootOf: () => parent, resolveMaxDepth: () => depth, startActivation: () => { activations++ },
      getProvider: name => name === 'spawn' ? provider : undefined }
    ctx.provide('agents', { get: id => id === root.id ? live : undefined })
    ctx.provide('subagents', service)
    const textRoot = (payload = {}, caller = root) =>
      invoke('host', { action: 'declare-text-root', payload: JSON.stringify(payload) }, caller)
    const before = calls.length
    for (const args of [null, false, 1, '', [], { identity: nativeIdentity }, { model: route.model },
      { tools: ['files'] }, { workspace: 'src' }, { project_id }]) {
      assert.equal((await textRoot(args)).isError, true)
    }
    assert.equal((await textRoot({}, { ...root })).isError, true)
    assert.equal((await textRoot({}, { id: 'ceo-l1-unbound' })).isError, true)
    live = null
    assert.equal((await textRoot()).isError, true)
    live = root
    parent = { id: 'another-root' }
    assert.equal((await textRoot()).isError, true)
    parent = root
    root.session.id = 'another-session'
    assert.equal((await textRoot()).isError, true)
    root.session.id = root.id
    for (provider of [undefined, { name: 'spawn' }, { ...spawn, name: 'other' }]) {
      assert.equal((await textRoot()).isError, true)
    }
    provider = spawn
    for (depth of [0, undefined, '1']) {
      assert.equal((await textRoot()).isError, true)
    }
    depth = 1
    const start = service.startActivation
    service.startActivation = undefined
    assert.equal((await textRoot()).isError, true)
    service.startActivation = start
    const selected = route
    for (route of [null, { provider: 'fixture' }, { model: 'other' }]) {
      assert.equal((await textRoot()).isError, true)
    }
    assert.equal(calls.length, before)
    route = selected
    const textResult = await textRoot()
    assert.equal(textResult.isError, false, JSON.stringify(textResult))
    assert.equal(calls.length, before + 1)
    assert.equal(calls.at(-1).url, '/api/v2/host/capabilities')
    const sent = calls.at(-1).body
    assert.deepEqual(sent.identity, nativeIdentity)
    assert.equal(sent.model, route.model)
    assert.deepEqual(sent.tools, ['text'])
    assert.equal(sent.sessions, 'SUPPORTED')
    assert.equal(sent.subagents, 'SUPPORTED')
    assert.equal(sent.workspace, '当前对话（仅文本）')
    assert.equal(sent.permission_coverage, 'PARTIAL')
    assert.ok(sent.permission_gaps.length && sent.source_refs.length)
    for (const feature of ['cancel', 'resume', 'events']) assert.equal(sent[feature], 'UNVERIFIED')
    assert.equal(sent.usage ?? 'UNAVAILABLE', 'UNAVAILABLE')
    route = { ...selected, model: 'already-bound' }
    const conflict = await textRoot()
    assert.equal(conflict.isError, true)
    assert.match(conflict.content[0].text, /409/)
    assert.equal(calls.length, before + 2)
    assert.equal(activations, 0)
  } finally {
    for (let i = 0; i < names.length; i++) {
      if (previous[i] === undefined) delete process.env[names[i]]
      else process.env[names[i]] = previous[i]
    }
    await ctx.fiber.dispose()
    await new Promise(resolve => server.close(resolve))
  }
})
