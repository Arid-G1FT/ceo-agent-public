import { createHmac, randomBytes, randomUUID } from 'node:crypto'

function configuredOrigin(value) {
  if (!value) return null
  const url = new URL(value)
  if (url.protocol !== 'https:' || url.origin !== value || url.username || url.password || url.port) {
    throw new Error('CEO_AGENT_DASHBOARD_ORIGIN must be an HTTPS origin without credentials, path or custom port')
  }
  return value
}
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const writes = new Map([['pause_project', 'PAUSED'], ['resume_project', 'ACTIVE']])
const actions = new Set(['subscribe_events', 'get_handoff', ...writes.keys()])
const byteLimit = 1024 * 1024

async function readReceipt(response) {
  const chunks = []
  let length = 0
  for await (const chunk of response.body) {
    length += chunk.length
    if (length > byteLimit) throw new RangeError('云项目回执超过 1 MiB')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

function checkLink(origin, value, project, request) {
  const prefix = origin + '/dashboard/?host_request=' + request + '#ticket=' + project + '.'
  if (typeof value !== 'string' || !value.startsWith(prefix) ||
      !/^[0-9]{1,16}\.[a-f0-9]{32}\.[a-f0-9]{64}$/.test(value.slice(prefix.length))) {
    throw new Error('机主确认链接未绑定本次云项目请求')
  }
  return value
}

export function createCloudProjectClient(host, fetcher = (...args) => globalThis.fetch(...args), dashboardOrigin = process.env.CEO_AGENT_DASHBOARD_ORIGIN) {
  if (!['dsh', 'codex'].includes(host)) throw new Error('未知宿主')
  // Only this process can resume its requests. Each project and native session has its own proof.
  const seed = randomBytes(32)
  return async function cloudProject({ project_id, action, cursor, request_id }, { session = '', signal } = {}) {
    if (host === 'dsh' && (typeof session !== 'string' || !session.trim())) {
      throw new Error('云端操作需要当前 DSH 原生 Agent 会话身份')
    }
    if (!uuid.test(project_id) || !actions.has(action) || (request_id !== undefined && !uuid.test(request_id))) {
      throw new Error('云项目、动作或回执编号无效')
    }
    if (cursor !== undefined && (action !== 'subscribe_events' || !Number.isSafeInteger(cursor) || cursor < 0)) {
      throw new Error('事件游标必须是非负安全整数')
    }
    const origin = configuredOrigin(dashboardOrigin)
    if (!origin) throw new Error("Cloud dashboard is disabled; configure CEO_AGENT_DASHBOARD_ORIGIN explicitly")
    const endpoint = origin + "/dashboard/api/host/request"
    const id = request_id ?? randomUUID()
    const reference = { authority: 'CLOUD_KERNEL', project_id, action, request_id: id }
    const body = { project_id, host, action, request_id: id, resume: request_id !== undefined }
    if (cursor !== undefined) body.cursor = cursor
    const proof = createHmac('sha256', seed).update(JSON.stringify([host, session, project_id])).digest('hex')
    const timeout = AbortSignal.timeout(10000)
    const unknown = { ...reference, status: 'OUTCOME_UNKNOWN', message: '连接未确认。使用相同项目、动作、游标和 request_id 查询原请求。' }
    let response
    try {
      response = await fetcher(endpoint, {
        method: 'POST', redirect: 'error', credentials: 'omit', cache: 'no-store',
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
        headers: { 'Content-Type': 'application/json', 'X-CEO-Host-Proof': proof },
        body: JSON.stringify(body),
      })
    } catch {
      return unknown
    }
    if (!response.ok) {
      await response.body?.cancel()
      throw new Error('云项目请求返回 HTTP ' + response.status + '，回执编号 ' + id)
    }
    let data
    try {
      data = await readReceipt(response)
    } catch (error) {
      if (error instanceof RangeError) throw new Error('云项目回执超过大小限制，回执编号 ' + id)
      return unknown
    }
    if (data?.project_id !== project_id || data.request_id !== id || data.action !== action ||
        (data.host !== undefined && data.host !== host)) throw new Error('云端回执的项目或操作不匹配')
    if (data.status === 'AWAITING_OWNER') {
      const url = checkLink(origin, data.url, project_id, id)
      return { ...reference, status: data.status, url,
        message: '请机主在原工作台核对请求 ' + id.slice(0, 8) + '。确认后用相同参数和 request_id 查询结果。' }
    }
    if (['DENIED', 'EXPIRED_OR_UNKNOWN'].includes(data.status)) return { ...reference, status: data.status }
    const result = data.result
    if (data.status !== 'OK' || !result || (writes.has(action)
      ? result.project_id !== project_id || result.status !== writes.get(action)
      : !Array.isArray(result.items))) throw new Error('云端操作结果与合同不符，回执编号 ' + id)
    if (action === 'subscribe_events' && ![result.next_cursor, result.latest_cursor].every(
      value => Number.isSafeInteger(value) && value >= 0)) throw new Error('云端事件游标无效')
    return { ...reference, status: 'OK', result }
  }
}
