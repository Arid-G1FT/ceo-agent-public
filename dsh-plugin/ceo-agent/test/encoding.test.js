import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { runHelper } from '../client.js'

test('Chinese helper output is decoded as UTF-8 on Windows', async () => {
  const payload = [{ project_id: 'project-1', title: '中文项目', deliverable: '交付物与审计追溯' }]
  const server = http.createServer((_request, response) => {
    response.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
    response.end(JSON.stringify(payload))
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  try {
    const result = await runHelper(['projects'], {
      env: {
        CEO_AGENT_BASE_URL: `http://127.0.0.1:${server.address().port}`,
        PYTHONUTF8: '0',
        PYTHONIOENCODING: '',
      },
    })
    assert.deepEqual(result, { items: payload })
    assert.ok(!JSON.stringify(result).includes('\uFFFD'))
  } finally {
    await new Promise(resolve => server.close(resolve))
  }
})
