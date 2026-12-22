import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

const pluginRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

test('all fourteen tools pass a real MCP stdio client with valid closure and UTF-8 results', async () => {
  const requests = []
  const responses = {
    'GET /health': { status: 'ok' },
    'GET /api/v1/system/status': { status: 'ok' },
    'GET /api/v1/provider/status': { provider: 'Fake' },
    'GET /api/v1/projects': [{ project_id: 'project-1', title: '中文项目' }],
    'POST /api/v1/projects': { project_id: 'project-1' },
    'POST /api/v1/projects/project-1/plan': { tasks: [{ task_id: 'task-1' }] },
    'GET /api/v1/projects/project-1/tasks': [{ task_id: 'task-1', status: 'DONE' }],
    'POST /api/v1/tasks/task-1/attempts': { attempt_id: 'attempt-1', status: 'UNVERIFIED' },
    'POST /api/v1/projects/project-1/attempts:run-ready': { attempts: [{ attempt_id: 'attempt-1' }], errors: [] },
    'GET /api/v1/attempts/attempt-1': { attempt_id: 'attempt-1', evidence: [], review: null },
    'POST /api/v1/attempts/attempt-1/evidence': { evidence_id: 'evidence-1' },
    'POST /api/v1/attempts/attempt-1/reviews': { review_id: 'review-1', status: 'AI_REVIEWED' },
    'POST /api/v1/attempts/attempt-1/reviews/auto': { review_id: 'review-2', status: 'AI_REVIEWED' },
    'GET /api/v1/decisions': [{ decision_id: 'decision-1' }],
    'GET /api/v1/projects/project-1/artifacts': [{ artifact_id: 'artifact-1' }],
  }
  const api = http.createServer((request, response) => {
    let body = ''
    request.setEncoding('utf8')
    request.on('data', chunk => { body += chunk })
    request.on('end', () => {
      const key = `${request.method} ${request.url}`
      requests.push({ key, body })
      const payload = responses[key]
      response.writeHead(payload ? 200 : 404, { 'Content-Type': 'application/json; charset=utf-8' })
      response.end(JSON.stringify(payload || { detail: 'not found' }))
    })
  })
  await new Promise((resolve, reject) => {
    api.once('error', reject)
    api.listen(0, '127.0.0.1', resolve)
  })
  const home = await mkdtemp(path.join(pluginRoot, 'test', 'home-'))
  await mkdir(path.join(home, 'services', 'control_plane'), { recursive: true })
  await mkdir(path.join(home, 'dsh-plugin', 'ceo-agent', 'scripts'), { recursive: true })
  await writeFile(path.join(home, 'package.json'), '{}')
  await writeFile(path.join(home, 'services', 'control_plane', 'main.py'), '')
  await copyFile(
    new URL('../../../dsh-plugin/ceo-agent/scripts/ceo_agent.py', import.meta.url),
    path.join(home, 'dsh-plugin', 'ceo-agent', 'scripts', 'ceo_agent.py'),
  )
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [path.join(pluginRoot, 'server', 'index.js')],
    cwd: pluginRoot,
    env: {
      ...process.env,
      CEO_AGENT_BASE_URL: `http://127.0.0.1:${api.address().port}`,
      CEO_AGENT_HOME: home,
      CEO_AGENT_PYTHON: process.env.CEO_AGENT_PYTHON || 'python',
      CEO_AGENT_PLUGIN_SOURCE: 'codex-plugin',
      PYTHONUTF8: '0',
      PYTHONIOENCODING: '',
    },
  })
  const client = new Client({ name: 'codex-plugin-test', version: '0.1.0' })
  try {
    await client.connect(transport)
    const listed = await client.listTools()
    const expectedNames = [
      'ceo_agent_status', 'ceo_agent_projects', 'ceo_agent_create_project',
      'ceo_agent_plan', 'ceo_agent_tasks', 'ceo_agent_run_task', 'ceo_agent_run_ready',
      'ceo_agent_attempt', 'ceo_agent_add_evidence', 'ceo_agent_submit_review', 'ceo_agent_auto_review',
      'ceo_agent_decisions', 'ceo_agent_artifacts', 'ceo_agent_feedback',
    ]
    assert.deepEqual(listed.tools.map(tool => tool.name), expectedNames)
    for (const tool of listed.tools) {
      assert.equal(tool.inputSchema.type, 'object')
      assert.equal(tool.outputSchema, undefined)
    }
    const call = async (name, args) => {
      const result = await client.callTool({ name, arguments: args })
      assert.notEqual(result.isError, true, JSON.stringify(result))
      assert.equal(typeof result.structuredContent, 'object')
      assert.equal(Array.isArray(result.structuredContent), false)
      return result
    }
    const results = [
      await call('ceo_agent_status', {}),
      await call('ceo_agent_projects', {}),
      await call('ceo_agent_create_project', { title: '中文项目', goal: '验证完整链路' }),
      await call('ceo_agent_plan', { project_id: 'project-1', complex: true }),
      await call('ceo_agent_tasks', { project_id: 'project-1' }),
      await call('ceo_agent_run_task', { task_id: 'task-1' }),
      await call('ceo_agent_run_ready', { project_id: 'project-1' }),
      await call('ceo_agent_attempt', { attempt_id: 'attempt-1' }),
      await call('ceo_agent_add_evidence', { attempt_id: 'attempt-1', artifact_id: 'artifact-1', statement: '哈希已核验' }),
      await call('ceo_agent_submit_review', { attempt_id: 'attempt-1', reviewer_id: 'independent-codex', evidence_refs: 'evidence-1', findings: '[]' }),
      await call('ceo_agent_auto_review', { attempt_id: 'attempt-1' }),
      await call('ceo_agent_decisions', {}),
      await call('ceo_agent_artifacts', { project_id: 'project-1' }),
      await call('ceo_agent_feedback', { project_id: 'project-1', message: '中文反馈 token=fake-value' }),
    ]
    assert.equal(results.length, 14)
    assert.match(results[1].content[0].text, /中文项目/)
    assert.ok(!results[1].content[0].text.includes('\uFFFD'))
    assert.deepEqual(results[1].structuredContent.items, responses['GET /api/v1/projects'])
    assert.deepEqual(results[11].structuredContent.items, responses['GET /api/v1/decisions'])
    assert.deepEqual(results[12].structuredContent.items, responses['GET /api/v1/projects/project-1/artifacts'])
    assert.equal(results[4].structuredContent.items[0].status, 'DONE')
    assert.equal(results[7].structuredContent.review, null)
    for (const key of ['POST /api/v1/tasks/task-1/attempts', 'POST /api/v1/projects/project-1/attempts:run-ready']) {
      const request = requests.find(request => request.key === key)
      assert.deepEqual(JSON.parse(request.body), { provider: 'fake' })
    }
    const review = JSON.parse(requests.find(request => request.key === 'POST /api/v1/attempts/attempt-1/reviews').body)
    assert.equal(review.reviewer_type, 'AGENT_SELF_REVIEW')
    assert.deepEqual(review.evidence_refs, ['evidence-1'])
    assert.equal(review.findings.at(-1).message, '未经人工抽验')
    const feedback = JSON.parse(await readFile(results[13].structuredContent.feedback_path, 'utf8'))
    assert.equal(feedback.status, 'OPEN')
    assert.equal(feedback.source, 'codex-plugin')
    assert.equal(feedback.message, '中文反馈 [REDACTED]')
  } finally {
    await client.close()
    await new Promise(resolve => api.close(resolve))
    await rm(home, { recursive: true, force: true })
  }
})
