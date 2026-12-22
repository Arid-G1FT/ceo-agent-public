import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { runHelper as dsh } from '../../../dsh-plugin/ceo-agent/client.js'
import { runHelper as codex } from '../server/client.js'

test('two native launchers invoke separate local helpers; unknown address never grants execution', async () => {
  const root = fileURLToPath(new URL('../../../', import.meta.url))
  const args = ['host', 'continuation-preview', '--payload', JSON.stringify({ project_id: '6743e6a1-0c1a-4ee6-a1cc-1185ace58229' })]
  const env = { CEO_AGENT_HOME: root, CEO_AGENT_BASE_URL: 'http://127.0.0.1:1',
    CEO_AGENT_PLUGIN_SOURCE: 'not-an-identity' }
  const [a, b] = await Promise.all([codex(args, { env }), dsh(args, { env })])
  assert.equal(a.adapter, 'codex')
  assert.equal(b.adapter, 'dsh')
  for (const preview of [a, b]) {
    assert.equal(preview.status, 'UNKNOWN')
    assert.equal(preview.write_authority, 'NONE')
    assert.equal(preview.provider_execution, 'NOT_RUN')
  }
})
