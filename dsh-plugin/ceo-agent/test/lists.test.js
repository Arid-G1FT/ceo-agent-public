import test, { after, before } from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools'
import { apply } from '../index.js'

const tools = []
apply({ tools: { register: tool => tools.push(tool) } })
const payloads = {
  '/api/v1/projects': [{ project_id: 'project-1' }],
  '/api/v1/decisions': [{ decision_id: 'decision-1' }],
  '/api/v1/projects/project-1/artifacts': [{ artifact_id: 'artifact-1' }],
}
let server
let previousBaseUrl

before(async () => {
  previousBaseUrl = process.env.CEO_AGENT_BASE_URL
  server = http.createServer((request, response) => {
    const payload = payloads[request.url]
    response.writeHead(payload ? 200 : 404, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify(payload || { detail: 'not found' }))
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  process.env.CEO_AGENT_BASE_URL = `http://127.0.0.1:${server.address().port}`
})

after(async () => {
  if (previousBaseUrl === undefined) delete process.env.CEO_AGENT_BASE_URL
  else process.env.CEO_AGENT_BASE_URL = previousBaseUrl
  await new Promise(resolve => server.close(resolve))
})

for (const [name, args, path] of [
  ['ceo_agent_projects', {}, '/api/v1/projects'],
  ['ceo_agent_decisions', {}, '/api/v1/decisions'],
  ['ceo_agent_artifacts', { project_id: 'project-1' }, '/api/v1/projects/project-1/artifacts'],
]) {
  test(`${name} returns a schema-valid list result`, async () => {
    const tool = tools.find(tool => tool.name === name)
    const result = await tool.execute(args, { signal: new AbortController().signal })
    assert.deepEqual(result, { items: payloads[path] })
    assert.doesNotThrow(() => validateJsonSchemaValue(tool.output.schema, result))
  })
}
