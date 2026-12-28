/** Body-free tool offers. Only the owner's one-shot Client RPC receives a verified text. */
import { randomUUID } from 'node:crypto'
import { TypertRemoteService } from '@deepseek-ai/dsh-typert-protocol'

const service = 'ceoChatFinal'
const offerLifetime = 5 * 60_000
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const insist = condition => {
  if (!condition) throw new Error('请在原负责人的当前聊天中重新选择一份已复核定稿。')
}

function original(ctx, agent) {
  return typeof agent?.id === 'string' && agent.id && !/^ceo-(?:l1|managed)-/.test(agent.id) &&
    agent.session?.id === agent.id && ctx.get('agents')?.get(agent.id) === agent &&
    ctx.get('subagents')?.rootOf?.(agent) === agent
}

function localEndpoint(project) {
  const base = new URL(process.env.CEO_AGENT_BASE_URL || 'http://127.0.0.1:8000')
  insist(base.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(base.hostname) &&
    !base.username && !base.password && !base.search && !base.hash && base.pathname === '/')
  return new URL('/api/v2/host/projects/' + project + '/chat-final', base)
}

async function send(url, body, signal) {
  const response = await fetch(url, {
    method: 'POST', redirect: 'error', signal, cache: 'no-store',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!response.ok) {
    await response.body?.cancel()
    throw new Error(response.status === 403
      ? '请核对原负责人会话和本机 Windows Hello 设置。'
      : '定稿未能核实或本次确认已取消。请重新核对当前版本。')
  }
  return response.json()
}

class ChatFinal extends TypertRemoteService {
  constructor(ctx) {
    super(ctx, service)
    this.offers = new Map()
  }

  async prepare(agent, data, signal) {
    insist(original(this.ctx, agent) && data && typeof data === 'object' && !Array.isArray(data) &&
      Object.keys(data).sort().join() === 'artifact_id,project_id,task_id,version')
    const { project_id, task_id, artifact_id, version } = data
    insist([project_id, task_id, artifact_id].every(id => typeof id === 'string' && uuid.test(id)) &&
      typeof version === 'string' && /^[1-9][0-9]{0,9}$/.test(version))
    const url = localEndpoint(project_id)
    const identity = { harness: 'dsh', agent_id: agent.id, provider_session_id: agent.id }
    const body = { task_id, artifact_id, version, identity }
    const session = agent.session
    const { project, task, name, proof, version: confirmed } = await send(url, body, signal)
    insist(!signal.aborted && original(this.ctx, agent) && session === agent.session &&
      confirmed === version && [project, task, name].every(s => typeof s === 'string' && s.length && s.length <= 512) &&
      typeof proof === 'string' && /^[0-9a-f]{64}$/.test(proof))
    const offer = randomUUID()
    this.offers.set(offer, { agent, session, url, body, proof, created: Date.now() })
    setTimeout(() => this.offers.delete(offer), offerLifetime).unref()
    return { status: 'AWAITING_OWNER', final: { project, task, name, artifact_id, version, offer } }
  }

  async show(sessionId, offer, code) {
    const call = this.ctx.invocation
    const item = this.offers.get(offer)
    insist(call?.peer?.principal?.kind === 'owner' && item && sessionId === item.agent.id &&
      typeof code === 'string' && /^[0-9A-F]{8}$/.test(code))
    const { agent, session, url, body, proof } = item
    const current = () => !call.signal.aborted && original(this.ctx, agent) && agent.session === session
    this.offers.delete(offer) // consume before the first await, including refusal and lost replies
    const age = Date.now() - item.created
    insist(age >= 0 && age < offerLifetime && current())
    const shown = await send(url, { ...body, show: { proof, code } }, call.signal)
    insist(current() && shown.proof === proof && typeof shown.content === 'string')
    return shown.content
  }
}

export function attachChatFinal(ctx) {
  const registry = ctx.get?.('typert')
  if (!registry?.register) return null
  const text = { mode: 'strict', typeSymbol: 'dsh-ceo-agent#text', create: () => ({
    parse(value) {
      insist(typeof value === 'string')
      return value
    },
  }) }
  const view = new ChatFinal(ctx)
  registry.register({
    package: 'dsh-ceo-agent', face: 'host', schemas: [], model: { services: [], events: [], objects: [] },
    invocations: [{
      id: 'dsh-ceo-agent#ceoChatFinal/show', namespace: service, service, method: 'show',
      invocation: { kind: 'direct' }, result: text,
      parameters: ['sessionId', 'offer', 'code'].map(name => ({ name, wire: name, source: 'json', codec: text })),
    }],
  })
  return view
}
