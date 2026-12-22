import test from 'node:test'
import assert from 'node:assert/strict'
import { createCloudProjectClient } from '../cloud-project.js'

const id = '10000000-0000-4000-8000-000000000001'
const other = '20000000-0000-4000-8000-000000000002'
const origin = 'https://ceo-dashboard.example.invalid'
process.env.CEO_AGENT_DASHBOARD_ORIGIN = origin
const events = { items: [], next_cursor: 7, latest_cursor: 7 }
function pending(body) {
  const ticket = body.project_id + '.1893456000.' + 'a'.repeat(32) + '.' + 'b'.repeat(64)
  return origin + '/dashboard/?host_request=' + body.request_id + '#ticket=' + ticket
}

test('owner confirmation binds the project, receipt and runtime without exposing the host proof', async () => {
  const calls = []
  const fetcher = async (url, options) => {
    const body = JSON.parse(options.body)
    calls.push({ body, proof: options.headers['X-CEO-Host-Proof'] })
    assert.equal(url, origin + '/dashboard/api/host/request')
    assert.equal(options.redirect, 'error')
    assert.equal(options.credentials, 'omit')
    const common = { project_id:body.project_id, request_id:body.request_id, action:body.action, host:body.host }
    return Response.json(body.resume ? { ...common, status:'OK', result:events }
      : { ...common, status:'AWAITING_OWNER', url:pending(body) })
  }
  const cloud = createCloudProjectClient('dsh', fetcher)
  const args = { project_id:id, action:'subscribe_events', cursor:7 }
  const context = { session:'first' }
  const first = await cloud(args, context)
  assert.equal(first.status, 'AWAITING_OWNER')
  assert.equal(first.authority, 'CLOUD_KERNEL')
  assert.equal(first.url, pending(calls[0].body))
  assert.match(calls[0].proof, /^[a-f0-9]{64}$/)
  assert.ok(!JSON.stringify(first).includes(calls[0].proof))
  const receipt = await cloud({ ...args, request_id:first.request_id }, context)
  assert.deepEqual(receipt.result, events)
  assert.equal(calls[0].proof, calls[1].proof)
  assert.equal(calls[1].body.resume, true)
  await cloud(args, { session:'second' })
  await cloud({ ...args, project_id:other }, context)
  const later = createCloudProjectClient('dsh', fetcher)
  await later(args, context)
  assert.equal(new Set([calls[0], ...calls.slice(2)].map(entry => entry.proof)).size, 4)
})

test('rejects unexpected actions, cursor, receipt bindings, links and oversize responses', async () => {
  const args = { project_id:id, action:'pause_project' }
  let count = 0
  const cloud = createCloudProjectClient('codex', async () => { count++; throw Error('wire') })
  for (const bad of [{ ...args, action:'grant' },{ ...args, project_id:'not-id' },{ ...args, cursor:2 },{ ...args, request_id:'invalid' }])
    await assert.rejects(cloud(bad))
  assert.equal(count, 0)
  for (const change of [
    body => ({ ...body, project_id:other }),
    body => ({ ...body, request_id:other }),
    body => ({ ...body, url:body.url.replace(origin, 'https://example.invalid') }),
    body => ({ ...body, url:body.url+'&key=test' }),
    body => ({ ...body, status:'OK', result: {project_id:other,status:'PAUSED'} }),
    body => ({ ...body, status:'OK', result: {project_id:id,status:'ACTIVE'} }),
  ]) {
    const client = createCloudProjectClient('codex', async (_url, opts) => {
      const body = JSON.parse(opts.body)
      return Response.json(change({project_id:body.project_id,request_id:body.request_id,host:body.host,action:body.action,status:'AWAITING_OWNER',url:pending(body)}))
    })
    await assert.rejects(client(args))
  }
  await assert.rejects(createCloudProjectClient('codex', async () => new Response('x'.repeat(1024*1024+1)))(args))
})

test('preserves a safe lookup ID on unknown transport outcomes without relaunching actions', async () => {
  const cloud = createCloudProjectClient('codex', async () => { throw Error('sensitive upstream body') })
  const result = await cloud({project_id:id,action:'resume_project'})
  assert.equal(result.status, 'OUTCOME_UNKNOWN')
  assert.match(result.request_id, /^[a-f0-9-]{36}$/)
  assert.ok(!JSON.stringify(result).includes('sensitive'))
})

test('interrupted body or incomplete JSON keeps the original lookup ID', async () => {
  for (const response of [new Response('{'), new Response(new ReadableStream({
    start(controller) { controller.error(new Error('temporary stream error')) },
  }))]) {
    let sent
    const cloud = createCloudProjectClient('codex', async (_url, options) => {
      sent = JSON.parse(options.body)
      return response
    })
    const outcome = await cloud({ project_id:id, action:'pause_project' })
    assert.equal(outcome.status, 'OUTCOME_UNKNOWN')
    assert.equal(outcome.request_id, sent.request_id)
  }
})

test('unconfigured or malformed cloud origin fails closed without fetch', async () => {
  let calls = 0
  const fetcher = async () => { calls++; throw Error('must not fetch') }
  const payload = { project_id: '10000000-0000-4000-8000-000000000001', action: 'pause_project' }
  for (const value of [null, 'http://example.com', 'https://user@example.com', 'https://example.com/path']) {
    await assert.rejects(createCloudProjectClient('codex', fetcher, value)(payload))
  }
  assert.equal(calls, 0)
})
