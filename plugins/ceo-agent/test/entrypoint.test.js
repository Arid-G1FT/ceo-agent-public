import test from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { runHelper } from '../server/client.js'

test('the Codex plugin resolves the helper inside its checkout by default', () => {
  const expected = fileURLToPath(new URL('../../../dsh-plugin/ceo-agent/scripts/ceo_agent.py', import.meta.url))
  const verified = new Error('helper path verified')
  assert.throws(() => runHelper(['home'], {
    env: { CEO_AGENT_HOME: '' },
    spawnImpl(_python, [script]) {
      assert.equal(script, expected)
      throw verified
    },
  }), error => error === verified)
})

test('MCP entrypoint starts through the Windows logical path', async () => {
  const logicalServer = fileURLToPath(new URL('../server/index.js', import.meta.url))
  const child = spawn(process.execPath, [logicalServer], { stdio: ['pipe', 'pipe', 'pipe'] })
  let stderr = ''
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', chunk => { stderr += chunk })
  try {
    const response = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`MCP entrypoint produced no initialize response: ${stderr}`)), 3000)
      child.stdout.setEncoding('utf8')
      child.stdout.once('data', chunk => {
        clearTimeout(timer)
        resolve(JSON.parse(chunk))
      })
      child.once('error', reject)
      child.stdin.write(JSON.stringify({
        jsonrpc: '2.0', id: 1, method: 'initialize',
        params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'logical-path-test', version: '0.1.0' } },
      }) + '\n')
    })
    assert.equal(response.jsonrpc, '2.0')
    assert.equal(response.id, 1)
    assert.equal(response.result.serverInfo.name, 'ceo-agent')
  } finally {
    child.kill()
  }
})
