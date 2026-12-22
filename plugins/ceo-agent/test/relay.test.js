import assert from 'node:assert/strict'
import test from 'node:test'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { createRelayServer } from '../server/relay.js'

const args = { base: 'http://127.0.0.1:8766', project: 'a1234567-1234-4234-8234-123456789012',
  credential: 'synthetic'.repeat(6) }
for (const entry of ['self', 'dot', 'muse']) {
  test(entry + ' connector exposes only scoped actions and never forwards credentials to another origin', async () => {
    const calls = []
    const server = createRelayServer({ ...args, entry, fetcher: async (url, opts) => {
      calls.push({ url, opts })
      return Response.json({ project_id: args.project, status: 'PENDING' })
    } })
    const [a, b] = InMemoryTransport.createLinkedPair()
    const client = new Client({ name: 'test', version: '1' })
    await server.connect(a)
    await client.connect(b)
    try {
      const list = await client.listTools()
      assert.deepEqual(list.tools.map(t => t.name).sort(), ['ack','artifact','cursor','intent','snapshot','take'])
      assert.ok(!JSON.stringify(list).includes(args.credential))
      const denied = await client.callTool({ name: 'intent', arguments: { project_id: 'wrong' } })
      assert.equal(denied.isError, true)
      assert.equal(calls.length, 0)
      const result = await client.callTool({ name: 'intent', arguments: { epoch: 1, request_id: 'unique', instruction: 'review next step' } })
      assert.equal(JSON.parse(result.content[0].text).status, 'PENDING')
      assert.equal(calls[0].url, args.base + '/v1/projects/' + args.project + '/call')
      assert.equal(calls[0].opts.redirect, 'error')
      assert.equal(JSON.parse(calls[0].opts.body).action, 'intent')
      assert.ok(!JSON.stringify(result).includes(args.credential))
    } finally {
      await client.close()
      await server.close()
    }
  })
}

test('relay endpoint is bound at startup, loopback or secure origin only', () => {
  assert.throws(() => createRelayServer({ ...args, entry: 'dot', project: 'a1234567-1234-1234-1234-123456789012' }))
  const withUserInfo = new URL('https://example.org')
  withUserInfo.username = 'invalid'
  withUserInfo.password = crypto.randomUUID()
  for (const base of ['http://example.org', withUserInfo.href, 'https://example.org/?foo']) {
    assert.throws(() => createRelayServer({ ...args, entry: 'dot', base }))
  }
})
