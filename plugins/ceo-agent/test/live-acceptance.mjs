import assert from 'node:assert/strict'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { writeFile } from 'node:fs/promises'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

const pluginRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const projectRoot = path.resolve(pluginRoot, '..', '..')
const baseUrl = process.env.CEO_AGENT_BASE_URL || 'http://127.0.0.1:8001'
const transport = new StdioClientTransport({
  command: process.execPath,
  args: [path.join(pluginRoot, 'server', 'index.js')],
  cwd: pluginRoot,
  env: { ...process.env, CEO_AGENT_BASE_URL: baseUrl, CEO_AGENT_PLUGIN_SOURCE: 'codex-plugin' },
})
const client = new Client({ name: 'codex-live-acceptance', version: '0.1.0' })
const call = async (name, args) => {
  const result = await client.callTool({ name, arguments: args })
  assert.notEqual(result.isError, true, `${name}: ${JSON.stringify(result)}`)
  return result.structuredContent
}
try {
  await client.connect(transport)
  const before = await call('ceo_agent_status', {})
  const project = await call('ceo_agent_create_project', {
    title: 'Codex 插件真实后端验收',
    goal: '通过真实 MCP stdio 与本地控制面完成一次 Fake 项目闭环，不调用真实模型。',
    deliverables: '可审计的模拟交付物',
  })
  const projectId = project.project_id
  const plan = await call('ceo_agent_plan', { project_id: projectId, complex: false })
  const taskId = plan.tasks[0].task_id
  const attempt = await call('ceo_agent_run_task', { task_id: taskId, provider: 'fake' })
  const attemptId = attempt.attempt_id
  const artifactId = attempt.artifact_ids[0]
  const evidence = await call('ceo_agent_add_evidence', {
    attempt_id: attemptId, artifact_id: artifactId,
    statement: '服务端已核对 Fake Artifact 的 SHA-256 与来源 Attempt；未经人工抽验。',
  })
  const review = await call('ceo_agent_submit_review', {
    attempt_id: attemptId, reviewer_id: 'codex-live-reviewer',
    evidence_refs: evidence.evidence_id, findings: '[]',
  })
  const finalAttempt = await call('ceo_agent_attempt', { attempt_id: attemptId })
  const tasks = await call('ceo_agent_tasks', { project_id: projectId })
  const artifacts = await call('ceo_agent_artifacts', { project_id: projectId })
  const projects = await call('ceo_agent_projects', {})
  const after = await call('ceo_agent_status', {})
  const savedProject = projects.items.find(item => item.project_id === projectId)
  assert.equal(tasks.items[0].status, 'DONE')
  assert.equal(savedProject.status, 'COMPLETED')
  assert.equal(finalAttempt.review.review_id, review.review_id)
  assert.equal(finalAttempt.evidence.length, 1)
  assert.ok(artifacts.items.some(item => item.artifact_id === artifactId))
  assert.equal(after.provider.real_requests, before.provider.real_requests)
  assert.equal(after.provider.total_tokens, before.provider.total_tokens)
  const summary = {
    status: 'PASS',
    transport: 'real MCP stdio client',
    backend: baseUrl,
    provider_execution: 'fake',
    project_id: projectId,
    task_id: taskId,
    attempt_id: attemptId,
    artifact_id: artifactId,
    evidence_id: evidence.evidence_id,
    review_id: review.review_id,
    task_status: tasks.items[0].status,
    project_status: savedProject.status,
    real_requests_before: before.provider.real_requests,
    real_requests_after: after.provider.real_requests,
    total_tokens_before: before.provider.total_tokens,
    total_tokens_after: after.provider.total_tokens,
    scope_note: '真实后端＋真实 MCP 协议的 Fake 闭环；不是 Codex 桌面宿主安装验收，未经人工抽验',
  }
  await writeFile(path.join(projectRoot, 'evidence', '2026-11-17-codex-live-acceptance.json'), JSON.stringify(summary, null, 2) + '\n')
  console.log(JSON.stringify(summary, null, 2))
} finally {
  await client.close()
}
