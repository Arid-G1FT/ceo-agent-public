import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { Context } from '@deepseek-ai/cordis'
import { ToolsService } from '@deepseek-ai/dsh-tools'
import * as nativeExecutor from '@deepseek-ai/dsh-tool-executor-native'
import * as ceoAgent from '../index.js'

test('all fourteen tools pass the real Cordis native execution pipeline', async () => {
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
  const server = http.createServer((request, response) => {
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
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const testDirectory = path.dirname(fileURLToPath(import.meta.url))
  const home = await mkdtemp(path.join(testDirectory, 'home-'))
  await mkdir(path.join(home, 'services', 'control_plane'), { recursive: true })
  await writeFile(path.join(home, 'package.json'), '{}')
  await writeFile(path.join(home, 'services', 'control_plane', 'main.py'), '')
  const names = ['CEO_AGENT_BASE_URL', 'CEO_AGENT_HOME', 'CEO_AGENT_PYTHON']
  const previous = Object.fromEntries(names.map(name => [name, process.env[name]]))
  process.env.CEO_AGENT_BASE_URL = `http://127.0.0.1:${server.address().port}`
  process.env.CEO_AGENT_HOME = home
  process.env.CEO_AGENT_PYTHON ||= 'python'
  try {
    const ctx = new Context()
    ctx.provide('systemPrompt', { tools: () => {} })
    await ctx.plugin(ToolsService)
    await ctx.plugin(nativeExecutor)
    await ctx.plugin(ceoAgent, { legacy: true })
    let sequence = 0
    const call = async (name, args) => {
      const batch = await ctx.tools.execute({
        calls: [{ type: 'tool-call', id: `pipeline-${++sequence}`, name, arguments: JSON.stringify(args) }],
        signal: new AbortController().signal,
      })
      const result = batch.results[0].result
      assert.equal(result.isError, false, JSON.stringify(result))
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
      await call('ceo_agent_submit_review', { attempt_id: 'attempt-1', reviewer_id: 'independent-dsh', evidence_refs: 'evidence-1', findings: '[]' }),
      await call('ceo_agent_auto_review', { attempt_id: 'attempt-1' }),
      await call('ceo_agent_decisions', {}),
      await call('ceo_agent_artifacts', { project_id: 'project-1' }),
      await call('ceo_agent_feedback', { project_id: 'project-1', message: '中文反馈 token=fake-value' }),
    ]
    assert.equal(results.length, 14)
    assert.match(results[1].content[0].text, /中文项目/)
    assert.equal(results[4].value.items[0].status, 'DONE')
    assert.deepEqual(results[7].value.review, null)
    for (const key of ['POST /api/v1/tasks/task-1/attempts', 'POST /api/v1/projects/project-1/attempts:run-ready']) {
      const request = requests.find(request => request.key === key)
      assert.deepEqual(JSON.parse(request.body), { provider: 'fake' })
    }
    const review = JSON.parse(requests.find(request => request.key === 'POST /api/v1/attempts/attempt-1/reviews').body)
    assert.equal(review.reviewer_type, 'AGENT_SELF_REVIEW')
    assert.equal(review.status, 'AI_REVIEWED')
    assert.deepEqual(review.evidence_refs, ['evidence-1'])
    assert.equal(review.findings.at(-1).message, '未经人工抽验')
    assert.equal(results[13].value.status, 'RECORDED')
    const feedback = JSON.parse(await readFile(results[13].value.feedback_path, 'utf8'))
    assert.equal(feedback.status, 'OPEN')
    assert.equal(feedback.message, '中文反馈 [REDACTED]')
  } finally {
    for (const name of names) {
      if (previous[name] === undefined) delete process.env[name]
      else process.env[name] = previous[name]
    }
    await new Promise(resolve => server.close(resolve))
    await rm(home, { recursive: true, force: true })
  }
})
