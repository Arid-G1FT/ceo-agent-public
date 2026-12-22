import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import path from 'node:path'
import { copyFile, mkdir, mkdtemp, rm } from 'node:fs/promises'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { runHelper } from '../client.js'

const root = path.resolve(fileURLToPath(new URL('../../../', import.meta.url)))

test('the DSH plugin and its helper default to their checkout', async () => {
  assert.deepEqual(await runHelper(['home'], { env: { CEO_AGENT_HOME: '' } }), { project_root: root })
})

test('a detached DSH plugin requires and uses CEO_AGENT_HOME', async t => {
  const copy = await mkdtemp(fileURLToPath(new URL('./portable-', import.meta.url)))
  t.after(() => rm(copy, { recursive: true, force: true }))
  await mkdir(path.join(copy, 'scripts'))
  for (const name of ['package.json', 'project.json', 'client.js', 'scripts/ceo_agent.py']) {
    await copyFile(new URL(`../${name}`, import.meta.url), path.join(copy, name))
  }
  const detached = await import(pathToFileURL(path.join(copy, 'client.js')))
  assert.throws(() => detached.runHelper(['home'], {
    env: { CEO_AGENT_HOME: '' },
    spawnImpl() { throw new Error('unexpected helper spawn') },
  }), /CEO_AGENT_HOME/)
  assert.deepEqual(await detached.runHelper(['home'], { env: { CEO_AGENT_HOME: root } }), { project_root: root })
})

test('aborting a DSH tool call terminates the Python helper', async () => {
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
