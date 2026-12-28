import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'

const plugin = new URL('../', import.meta.url)
const exampleId = '10000000-0000-4000-8000-000000000001'
const reportUrl = `http://127.0.0.1:8000/api/v2/host/projects/${exampleId}/kickoff-report`
const localBase = 'http://127.0.0.1:18042'
const decisionsUrl = `${localBase}/api/v1/decisions?project_id=${exampleId}`
const artifactsUrl = `${localBase}/api/v1/projects/${exampleId}/artifacts`
const binding = { authority: 'LOCAL_KERNEL', project_id: exampleId, location: localBase }

function elements(node) {
  if (node === null || typeof node !== 'object') return []
  return [node, ...node.children.flatMap(elements)]
}

const links = card => elements(card).filter(node => node.type === 'a').map(node => node.props.href)

test('DSH Web Client registers safe, distinct tool cards in the official keyed slot', () => {
  const manifest = JSON.parse(readFileSync(new URL('package.json', plugin), 'utf8'))
  assert.equal(manifest.dsh.client?.platform, 'web')
  const entry = manifest.exports['./client']
  assert.ok(manifest.files.includes(entry.slice(2)))
  let contribution
  vm.runInNewContext(readFileSync(new URL(entry, plugin), 'utf8'), {
    URL,
    window: { __ModuleLoader__: { load({ id, factory }) {
      assert.equal(id, manifest.name)
      contribution = factory(name => {
        assert.equal(name, 'react')
        return { createElement: (type, props, ...children) => ({ type, props, children }) }
      })
    } } },
  })

  const registered = new Map()
  contribution.apply({ slots: {
    inject(name, register) {
      assert.equal(name, 'tool.call.toolview')
      Array.from(register())
    },
    register({ name, key }, component) {
      assert.equal(name, 'tool.call.toolview')
      registered.set(key, component)
    },
  } })
  assert.deepEqual([...registered.keys()].sort(), ['ceo_agent_artifacts', 'ceo_agent_decisions', 'ceo_agent_host'])

  const render = (toolName, args, info = {}, phase = 'result') => registered.get(toolName)({
    toolName, phase, block: { call: { argsRaw: JSON.stringify(args) }, argsRaw: JSON.stringify(args), ...info },
  })
  const approvalArgs = { action: 'kickoff-report', payload: JSON.stringify({ project_id: exampleId }) }
  const approval = render('ceo_agent_host', approvalArgs, { meta: { url: reportUrl } })
  const decisions = render('ceo_agent_decisions', { project_id: exampleId },
    { meta: { ...binding, count: 2, pending: 1, detail_url: decisionsUrl } })
  const artifacts = render('ceo_agent_artifacts', { project_id: exampleId },
    { meta: { ...binding, count: 1, detail_url: artifactsUrl } })
  assert.match(JSON.stringify(approval), /审批请求.*报告已就绪/)
  assert.match(JSON.stringify(decisions), /待决策.*待处理 1 项，共 2 项/)
  assert.match(JSON.stringify(artifacts), /交付产物.*已登记 1 项/)
  assert.ok([approval, decisions, artifacts].every(card => JSON.stringify(card).includes(exampleId)))
  assert.ok([approval, decisions, artifacts].every(card => JSON.stringify(card).includes('本机 Kernel')))
  assert.deepEqual(links(approval), [reportUrl])
  assert.deepEqual(links(decisions), [decisionsUrl])
  assert.deepEqual(links(artifacts), [artifactsUrl])

  for (const url of ['javascript:alert(1)', 'https://outside.example/a', reportUrl + '?secret=x']) {
    assert.deepEqual(links(render('ceo_agent_host', approvalArgs, { meta: { url } })), [])
  }
  for (const bad of [
    { detail_url: decisionsUrl.replace('18042', '8000') },
    { detail_url: decisionsUrl.replace(exampleId, 'other') },
    { detail_url: decisionsUrl + '&project_id=other' },
    { detail_url: decisionsUrl + '#fragment' },
    { authority: 'CLOUD_KERNEL', detail_url: decisionsUrl },
    { project_id: 'other', detail_url: decisionsUrl },
    { location: 'http://outside.example', detail_url: decisionsUrl },
  ]) {
    assert.deepEqual(links(render('ceo_agent_decisions', { project_id: exampleId }, {
      meta: { ...binding, count: 2, pending: 1, ...bad },
    })), [])
  }
  const historical = render('ceo_agent_artifacts', { project_id: exampleId }, { meta: { count: 1 } })
  assert.match(JSON.stringify(historical), /已登记 1 项/)
  assert.deepEqual(links(historical), [])
  const global = render('ceo_agent_decisions', {}, { meta: { count: 0, pending: 0 } })
  assert.match(JSON.stringify(global), /全部本机项目/)
  assert.deepEqual(links(global), [])
  assert.match(JSON.stringify(render('ceo_agent_artifacts', { project_id: exampleId }, { meta: binding })), /详情不可用/)
  assert.match(JSON.stringify(render('ceo_agent_artifacts', { project_id: exampleId }, {}, 'start')), /读取中/)
  assert.match(JSON.stringify(render('ceo_agent_decisions', {}, { isError: true })), /读取失败/)
  assert.match(JSON.stringify(render('ceo_agent_decisions', {}, { meta: { count: -1, pending: 7 } })), /详情不可用/)
  const ordinary = render('ceo_agent_host', { action: 'identity' }, { content: [{ type: 'text', text: 'OBSERVED' }] })
  assert.match(JSON.stringify(ordinary), /ceo_agent_host.*OBSERVED/)
})

test('the final card displays only a trusted click result as plain text in the active chat', async () => {
  const original = '　第一行\n\n<img src="not-a-link"> **原文**'
  const artifact = '21000000-0000-4000-8000-000000000002'
  const final = { offer: exampleId, artifact_id: artifact, name: '同名.txt', task: '值班卡', project: '参观', version: '1' }
  const argsRaw = JSON.stringify({ action: 'chat-final' })
  const block = { call: { argsRaw }, meta: { authority: 'LOCAL_KERNEL', final } }
  let component, pluginView, cleanup, retained = true, resolve
  const calls = [], state = []
  let slot
  const react = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useState(initial) {
      const n = slot++
      if (!(n in state)) state[n] = typeof initial === 'function' ? initial() : initial
      return [state[n], value => { state[n] = value }]
    },
    useEffect(fn) { cleanup ??= fn() },
    useRef: () => state[slot++] ??= { current: null },
  }
  vm.runInNewContext(readFileSync(new URL('client-view.js', plugin), 'utf8'), {
    URL, AbortController, crypto: { getRandomValues: a => a.fill(0xAE2436B5) },
    window: { __ModuleLoader__: { load({ factory }) { pluginView = factory(() => react) } } },
  })
  const rpc = { call(...args) { calls.push(args); return new Promise(done => { resolve = done }) } }
  pluginView.apply({
    get(key) { if (key === 'connection') return { rpc } },
    slots: {
      inject(_key, fn) { Array.from(fn()) },
      register({ key }, fn) { if (key === 'ceo_agent_host') component = fn },
    },
  })
  const owner = () => component({ toolName: 'ceo_agent_host', phase: 'result', sessionId: 'current',
    block, useSessionRetainInfo: () => ({ retainedBy: { mainView: retained ? 1 : 0 } }) })
  const draw = node => { slot = 0; return node.type(node.props) }
  const find = (el, type) => el?.type === type ? el : el?.children?.map(x => find(x, type)).find(Boolean)
  const card = draw(owner())
  assert.match(JSON.stringify(card), /值班卡/)
  assert.ok(JSON.stringify(card).includes(artifact))
  final.artifact_id = exampleId
  assert.ok(!JSON.stringify(draw(owner())).includes(artifact))
  final.artifact_id = artifact
  assert.equal(calls.length, 0)
  const click = find(card, 'button').props.onClick
  await click({ isTrusted: false })
  assert.equal(calls.length, 0)
  const request = click({ isTrusted: true })
  assert.match(JSON.stringify(draw(owner())), /核对码 AE2436B5/)
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0].slice(0, 2), ['/api', 'ceoChatFinal/show'])
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0][2].args)),
    { sessionId: 'current', offer: exampleId, code: 'AE2436B5' })
  resolve({ ok: true, value: original })
  await request
  const shown = draw(owner())
  const pre = find(shown, 'pre')
  assert.equal(pre.children[0], original)
  assert.equal(pre.props.dangerouslySetInnerHTML, undefined)
  assert.equal(find(shown, 'a'), undefined)
  assert.equal(find(shown, 'button'), undefined)
  assert.equal(JSON.stringify(block).includes('第一行'), false)
  retained = false
  assert.equal(find(draw(owner()), 'pre'), undefined)
  cleanup()
  assert.ok(calls[0][3].aborted)
})
