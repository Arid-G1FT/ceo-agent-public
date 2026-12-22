import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { runHelper } from '../server/client.js'

test('aborting a Codex MCP call terminates the Python helper', async () => {
  const server = http.createServer(() => {})
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const controller = new AbortController()
  try {
    const pending = runHelper(['projects'], {
      env: { CEO_AGENT_BASE_URL: `http://127.0.0.1:${server.address().port}` },
      signal: controller.signal,
    })
    setTimeout(() => controller.abort(), 50)
    await assert.rejects(pending, error => error?.name === 'AbortError')
  } finally {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  }
})
