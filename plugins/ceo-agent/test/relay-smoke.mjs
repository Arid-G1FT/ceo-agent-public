// Standalone client for tests/addendum/relay_probe.py. Only receives an ephemeral test binding.
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

const client = new Client({ name: 'isolated-connector', version: '1.0' })
const transport = new StdioClientTransport({
  command: process.execPath,
  args: [fileURLToPath(new URL('../server/relay.js', import.meta.url))],
  env: Object.fromEntries(['CEO_RELAY_ORIGIN', 'CEO_RELAY_ENTRY', 'CEO_RELAY_PROJECT', 'CEO_RELAY_CREDENTIAL']
    .map(name => [name, process.env[name]])),
})
async function call(name, args = {}) {
  const result = await client.callTool({ name, arguments: args })
  assert.ok(!result.isError, name)
  return JSON.parse(result.content[0].text)
}
try {
  await client.connect(transport)
  const tools = await client.listTools()
  assert.deepEqual(tools.tools.map(t => t.name).sort(), ['ack', 'artifact', 'cursor', 'intent', 'snapshot', 'take'])
  const snap = await call('snapshot')
  const { epoch, primary } = snap
  assert.equal(snap.preferences[0].version, 2)
  assert.equal(snap.preferences[0].statement, 'compact')
  const artifact = await call('artifact', { artifact_id: snap.artifacts[0].artifact_id })
  assert.equal(artifact.content, 'accepted revision')
  const intent = { request_id: 'reconnect', instruction: 'check the draft', epoch }
  const receipt = { primary, epoch, artifact: artifact.sha256 }
  if (primary) {
    const decision = await call('intent', intent)
    assert.equal(decision.status, 'PENDING')
    await call('cursor', { epoch, cursor: snap.latest_cursor })
    const delivery = await call('take', { epoch, schedule_id: snap.reminders[0].schedule_id })
    if (delivery.payload) {
      const ack = await call('ack', { epoch, delivery_id: delivery.delivery_id, receipt: 'local-receiver:1' })
      assert.equal(ack.status, 'DELIVERED')
    } else {
      assert.equal(delivery.status, 'DELIVERED')
    }
    Object.assign(receipt, { decision: decision.decision_id, delivery: delivery.delivery_id, payload: !!delivery.payload })
  } else {
    assert.ok((await client.callTool({ name: 'intent', arguments: intent })).isError)
  }
  console.log(JSON.stringify(receipt))
} finally {
  await client.close()
}
