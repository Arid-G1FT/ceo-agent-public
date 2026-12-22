import { spawn } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.dirname(fileURLToPath(import.meta.url))
const script = path.join(root, 'scripts', 'ceo_agent.py')
const configured = JSON.parse(readFileSync(path.join(root, 'project.json'), 'utf8'))

function projectHome(env) {
  const home = env.CEO_AGENT_HOME ? path.resolve(env.CEO_AGENT_HOME) : path.resolve(root, configured.root)
  if (!existsSync(path.join(home, 'package.json')) || !existsSync(path.join(home, 'services', 'control_plane', 'main.py'))) {
    throw new Error('CEO_AGENT_HOME must point to the ceo-agent-v1 project root')
  }
  return home
}

function validateApi(env) {
  const base = new URL(env.CEO_AGENT_BASE_URL || 'http://127.0.0.1:8000')
  if (base.protocol !== 'http:' || !['127.0.0.1', 'localhost', '::1'].includes(base.hostname) || base.username || base.password || base.search || base.hash) {
    throw new Error('CEO Agent API must use a local loopback HTTP address')
  }
}

export function runHelper(args, options = {}) {
  const env = { ...process.env, ...options.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }
  if (args[0] === 'host' && args[1] === 'continuation-preview') env.CEO_AGENT_PLUGIN_SOURCE = 'dsh-plugin'
  delete env.CEO_AGENT_DSH_HOST_PROOF
  validateApi(env)
  const home = projectHome(env)
  const bundledPython = path.join(home, '.venv', 'Scripts', 'python.exe')
  const python = env.CEO_AGENT_PYTHON || (existsSync(bundledPython) ? bundledPython : 'python')
  const launch = args[0] === 'open-dashboard'
  const childEnv = launch ? Object.fromEntries(Object.entries(env).filter(([key]) =>
    ['path', 'systemroot', 'windir'].includes(key.toLowerCase()))) : env
  const child = (options.spawnImpl || spawn)(python, [...(launch ? ['-I', '-B', '-X', 'utf8'] : []), script, ...args], {
    env: childEnv,
    shell: false,
    windowsHide: true,
    signal: options.signal,
  })
  return new Promise((resolve, reject) => {
    let stdout = ''
    let stderr = ''
    const timer = setTimeout(() => {
      child.kill()
      reject(new Error('CEO Agent helper timed out'))
    }, options.timeoutMs || 20000)
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', chunk => { stdout += chunk })
    child.stderr.on('data', chunk => { stderr += chunk })
    child.on('error', error => {
      clearTimeout(timer)
      reject(error)
    })
    child.on('close', code => {
      clearTimeout(timer)
      if (stdout.length + stderr.length > 1024 * 1024) {
        reject(new Error('CEO Agent helper output exceeded 1 MiB'))
      } else if (code !== 0) {
        reject(new Error(stderr.trim() || `CEO Agent helper exited with code ${code}`))
      } else {
        try {
          const result = JSON.parse(stdout)
          resolve(Array.isArray(result) ? { items: result } : result)
        } catch {
          reject(new Error('CEO Agent helper returned invalid JSON'))
        }
      }
    })
  })
}
