import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const readJson = async path => JSON.parse(await readFile(new URL(path, import.meta.url), 'utf8'))

test('portable and compatibility manifests expose the local MCP server and skill', async () => {
  const manifest = await readJson('../plugin.json')
  const compatibility = await readJson('../.codex-plugin/plugin.json')
  const pkg = await readJson('../package.json')
  assert.equal(manifest.version, '0.2.1')
  assert.equal(compatibility.version, manifest.version)
  assert.equal(pkg.version, manifest.version)
  const mcp = await readJson('../mcp.json')
  const legacyMcp = await readJson('../.mcp.json')
  assert.equal(manifest.$schema, 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json')
  assert.equal(manifest.name, 'ceo-agent')
  assert.equal(manifest.extensions['com.openai'].requires_local_executor, true)
  assert.equal(compatibility.skills, './skills/')
  assert.equal(compatibility.mcpServers, './.mcp.json')
  for (const ui of [manifest.extensions['com.openai'].interface, compatibility.interface]) {
    assert.match(ui.longDescription, /Dot.*独立/)
    assert.match(ui.defaultPrompt[0], /Dot.*不建/)
  }
  for (const [server, portable] of [[mcp.mcpServers['ceo-agent'], true], [legacyMcp.mcpServers['ceo-agent'], false]]) {
    assert.equal(server.command, 'node')
    assert.deepEqual(server.args, ['${PLUGIN_ROOT}/server/index.js'])
    assert.equal(server.cwd, '${PLUGIN_ROOT}')
    assert.equal(server.env.CEO_AGENT_PLUGIN_SOURCE, 'codex-plugin')
    assert.equal(server.type === 'stdio', portable)
  }
  const skill = await readFile(new URL('../skills/ceo-agent/SKILL.md', import.meta.url), 'utf8')
  assert.match(skill, /^---\nname: ceo-agent\ndescription: /)
  assert.match(skill, /未经人工抽验/)
  assert.match(skill, /已连接的 Windows.*本机 Codex 任务/)
  assert.match(skill, /同一个本机任务/)
  assert.match(skill, /上游验收回执/)
  assert.doesNotMatch(skill, /明确插件尚未升级|dot\.mjs/)
  for (const term of ['draft-info', 'draft-intake', 'return_to_dot', 'from_dot', 'settle_only', 'NEEDS_OWNER']) {
    assert.ok(skill.includes(term), term)
  }
})

test('repo marketplace points only to the local plugin', async () => {
  const marketplace = await readJson('../../../.agents/plugins/marketplace.json')
  assert.equal(marketplace.name, 'ceo-agent-local')
  assert.equal(marketplace.plugins.length, 1)
  assert.deepEqual(marketplace.plugins[0].source, { source: 'local', path: './plugins/ceo-agent' })
  assert.equal(marketplace.plugins[0].policy.installation, 'AVAILABLE')
})
