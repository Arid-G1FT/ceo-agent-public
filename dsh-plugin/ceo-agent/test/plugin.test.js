import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { apply, inject, name } from '../index.js'
import { runHelper } from '../client.js'

const manifest = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))

function registry(config) {
  const tools = []
  apply({ tools: { register: tool => tools.push(tool) } }, config)
  return tools
}

test('manifest is a DSH host plugin package', () => {
  assert.equal(manifest.name, 'dsh-ceo-agent')
  assert.equal(manifest.main, 'index.js')
  assert.equal(manifest.type, 'module')
  assert.equal(manifest.dsh.bundle.patch, './cordis.patch.yml')
  assert.ok(manifest.engines.dsh.includes('0.2.2-rc.1'))
  assert.ok(manifest.peerDependencies['@deepseek-ai/dsh-tools'])
})

test('patch loads the host package', async () => {
  const patch = await readFile(new URL('../cordis.patch.yml', import.meta.url), 'utf8')
  assert.match(patch, /- insert:/)
  assert.match(patch, /id: dsh-ceo-agent/)
  assert.match(patch, /name: dsh-ceo-agent/)
})

test('default and installed profiles expose V2 without V1 mutation tools', () => {
  const names = [
    'ceo_agent_status', 'ceo_agent_projects', 'ceo_agent_tasks',
    'ceo_agent_attempt', 'ceo_agent_decisions', 'ceo_agent_artifacts',
    'ceo_agent_feedback', 'ceo_agent_coordinator', 'ceo_agent_host',
    'ceo_agent_open_dashboard', 'ceo_agent_subscribe_events', 'ceo_agent_get_handoff',
    'ceo_agent_pause_project', 'ceo_agent_resume_project',
  ]
  for (const config of [undefined, { v2: true }, { legacy: false }, { legacy: 'true' }]) {
    const tools = registry(config)
    assert.deepEqual(tools.map(tool => tool.name), names)
    const guide = tools.find(tool => tool.name === 'ceo_agent_host').parameters.properties.payload.description
    assert.match(guide, /identity, declare and claim each require payload \`\{\}\`/)
    assert.match(guide, /reviewer review accepts only conclusion, findings, unverified/)
    assert.match(guide, /root_capability_id.*text.*permissions.*tools/)
    assert.match(guide, /files.*dispatch_workspace.*charter.*read.*write/)
    assert.match(guide, /independent_reviewer.*不单独派任务/)
    assert.match(guide, /复核节点.*profile.*independent_reviewer.*review.*不能/u)
    assert.match(guide, /最近.*independent_reviewer.*不得跳过.*只读/)
    assert.match(guide, /多名.*即使.*每张工单.*reviewer.*节点.*key.*确认/)
    assert.match(guide, /目标文件的父目录.*已存在.*不扩大权限/)
      assert.match(guide, /先.*分工.*读写范围.*模型额度.*明确批准.*才.*plan \{project_id/)
      assert.match(guide, /仅.*规划.*不得.*plan.*冻结/)
    assert.match(guide, /plan.*project_id.*nodes.*tasks.*profile.*mission.*reason.*dependencies/)
    assert.match(guide, /kickoff-report.*project_id.*模型额度.*确认.*dispatch-next/)
      assert.match(guide, /kickoff-report.*revision.*不一致.*停止.*dispatch-next/)
    assert.match(guide, /仅适用于普通手动会话。declare：.*identity: \{harness, provider_session_id, agent_id\}/)
  }
})

test('native kickoff distinguishes tool permissions from model use and orders the first report', () => {
  const host = registry().find(tool => tool.name === 'ceo_agent_host')
  const guide = host.parameters.properties.payload.description
  assert.doesNotMatch(host.description, /先\s*action=kickoff-report/u)
  assert.match(host.description, /绑定.*计划.*kickoff-report.*只读/u)
  assert.match(guide, /DSH.*模型.*未核实/u)
  assert.match(guide, /工单.*联网.*模型.*远程.*计费/u)
  assert.match(guide, /同一.*范围.*无需重复/u)
})

test('conditional kickoff names the reviewer, recipient task and authorized handoff before approval', () => {
  const host = registry().find(tool => tool.name === 'ceo_agent_host')
  const guide = host.parameters.properties.payload.description
  const proposal = guide.slice(0, guide.indexOf('才可调用 plan {'))
  assert.match(proposal, /原有分工核对.*逐前件.*条件原句.*谁独审.*接收角色.*后项任务.*哪份原件.*只传开工信号/u)
  assert.match(proposal, /原话同时明确.*唯一.*接收角色.*具体原件.*单一前件/u)
  assert.match(proposal, /请把 report\.txt 交给撰稿组。/u)
  assert.match(proposal, /默认只传开工信号.*没点名.*否定.*含糊.*冲突.*只传开工信号/u)
})

test('conditional kickoff is registered and reconciled with the saved plan before dispatch', () => {
  const host = registry().find(tool => tool.name === 'ceo_agent_host')
  const guide = host.parameters.properties.payload.description
  assert.match(guide, /明确.*必须.*start_conditions=.*完整条件原句.*不能只.*前件与后项.*描述/u)
  assert.match(guide, /普通无条件工单.*未限定原件.*读取前件全部原件/u)
  assert.match(guide, /reviewed_inputs.*部分前件/u)
  assert.match(guide, /本人批准.*仍由用户决定/u)
  assert.match(guide, /kickoff-report \{project_id\}[^。]*只返回元信息和本机报告链接/u)
  assert.match(guide, /核对 plan 回执的 kickoff_report\.revision 与 kickoff-report 回执的 revision 一致/u)
  assert.match(guide, /plan 回执的 tasks\[\] 逐前件核对开工条件登记和原句、后项任务、指定原件或仅传信号/u)
  assert.match(guide, /后项的 node_id 和前件的 reviewer_node_id[^。]*nodes\[\] 按 node_id 查接收角色和实际独审[^。]*自动选出/u)
  assert.match(guide, /条件未登记[^。]*不一致[^。]*无法核实[^。]*停止派工并说明差异.*批准覆盖该版本后才能 dispatch-next/u)
})

test('ordinary kickoff links the request and carries task facts without copying the conversation', () => {
  const guide = name => registry().find(tool => tool.name === name).parameters.properties.payload.description
  const chat = guide('ceo_agent_coordinator')
  assert.match(chat, /SAVED_AWAITING_REPLY.*message_id.*不.*重发/u)
  assert.match(chat, /原需求.*message_id.*不能.*同意句/u)
  assert.match(chat, /确认.*原需求.*只.*send.*一次/u)
  assert.match(chat, /单纯.*同意.*宿主.*不.*send/u)
  assert.match(chat, /新条件.*确认/u)
  assert.match(chat, /goal.*业务条件/u)
  assert.match(chat, /constraints.*所有.*共享.*任务描述/u)
  assert.match(chat, /内部.*具体.*不.*共享/u)
  assert.match(chat, /读.*写.*工具联网.*发送/u)
  assert.match(chat, /expected_deliverables.*用户.*内部复核/u)
  const status = registry().find(tool => tool.name === 'ceo_agent_status')
  assert.match(status.description, /provider.*Kimi.*不.*DSH/u)
  assert.match(chat, /原需求.*待回复.*message_id/u)
  assert.match(chat, /已回复.*不得重复.*新.*明确.*建项目.*不清.*先问/u)
  const host = guide('ceo_agent_host')
  assert.match(host, /description.*执行.*复核.*必要.*条件/u)
  assert.match(host, /不.*整段对话/u)
  assert.match(host, /kickoff-report.*任务.*条件/u)
  assert.match(host, /纯文字.*declare-text-root.*\{\}.*capability_id/u)
  assert.match(host, /纯文字.*省略.*dispatch_workspace/u)
  assert.match(host, /同一.*根.*模型.*仅.*text.*复用.*回执/u)
  assert.match(host, /409.*保留.*草稿.*不.*重试/u)
  assert.match(host, /用户.*职责.*不用.*字段名/u)
  assert.match(host, /permissions.*字符串数组.*执行.*\["text"\].*协调.*复核.*\["text","review"\]/u)
  assert.match(host, /tasks.*只.*执行.*提交后.*自动.*复核.*不.*依赖/u)
  assert.match(host, /公开任务.*内部细节.*反例/u)
  assert.match(host, /不同受众.*每份.*确认.*description=.*excerpts.*原话.*标题/u)
  assert.match(host, /只需等.*复核.*reviewed_inputs.*dependencies.*excerpts.*不得预填.*consume/u)
})

test('coordinator schema exposes the native conversation and draft project path', () => {
  const tool = registry().find(item => item.name === 'ceo_agent_coordinator')
  const { action, payload } = tool.parameters.properties
  for (const name of ['status', 'session', 'threads', 'thread', 'thread-read', 'send', 'respond']) {
    assert.ok(action.description.includes(name), `Missing coordinator action ${name}`)
  }
  assert.match(payload.description, /session \{harness, provider_session_id\}/)
  assert.match(payload.description, /thread-read \{thread_id\}/)
  assert.match(payload.description, /send \{session_id, thread_id, content, dedupe_key\}/)
  assert.match(payload.description, /respond \{message_id, session_id, content, dedupe_key, proposal\}/)
  assert.match(payload.description, /ceo_agent_projects.*复用/)
  assert.match(payload.description, /direct_answer.*空对象/)
  assert.match(payload.description, /project.*title.*goal.*草稿.*ceo_agent_host/)
  assert.match(payload.description, /UNCONFIGURED.*已保存/)
})

test('boolean legacy opt-in exposes the old tools alongside V2', () => {
  const tools = registry({ legacy: true })
  assert.equal(name, 'dsh-ceo-agent')
  assert.deepEqual(inject, ['tools'])
  assert.deepEqual(tools.map(tool => tool.name), [
    'ceo_agent_status', 'ceo_agent_projects', 'ceo_agent_create_project',
    'ceo_agent_plan', 'ceo_agent_tasks', 'ceo_agent_run_task', 'ceo_agent_run_ready',
    'ceo_agent_attempt', 'ceo_agent_add_evidence', 'ceo_agent_submit_review', 'ceo_agent_auto_review',
    'ceo_agent_decisions', 'ceo_agent_artifacts', 'ceo_agent_feedback',
    'ceo_agent_coordinator', 'ceo_agent_host',
    'ceo_agent_open_dashboard', 'ceo_agent_subscribe_events', 'ceo_agent_get_handoff',
    'ceo_agent_pause_project', 'ceo_agent_resume_project',
  ])
  for (const tool of tools) assert.equal(typeof tool.execute, 'function')
})

test('task execution defaults to Fake and explicit Kimi is preserved', async () => {
  const tool = registry({ legacy: true }).find(tool => tool.name === 'ceo_agent_run_task')
  assert.equal(tool.parameters.properties.provider.default, 'fake')
  assert.deepEqual(tool.parameters.properties.provider.enum, ['fake', 'kimi'])
})

test('helper rejects non-loopback API addresses', async () => {
  assert.throws(
    () => runHelper(['status'], { env: { CEO_AGENT_BASE_URL: 'https://example.com' } }),
    /loopback/,
  )
})

test('feedback remains OPEN and marked for manual sampling', async () => {
  const helper = await readFile(new URL('../scripts/ceo_agent.py', import.meta.url), 'utf8')
  assert.match(helper, /"status": "OPEN"/)
  assert.match(helper, /"review_note": "未经人工抽验"/)
  assert.match(helper, /SECRET\.sub\("\[REDACTED\]"/)
})

test('long-running calls outlive the 120 second provider contract', async () => {
  const tools = registry({ legacy: true })
  for (const name of ['ceo_agent_run_task', 'ceo_agent_run_ready', 'ceo_agent_auto_review']) {
    assert.equal(tools.find(tool => tool.name === name).timeoutMs, 135000)
  }
  assert.equal(tools.find(tool => tool.name === 'ceo_agent_projects').timeoutMs, 25000)
  const client = await readFile(new URL('../client.js', import.meta.url), 'utf8')
  const helper = await readFile(new URL('../scripts/ceo_agent.py', import.meta.url), 'utf8')
  assert.match(client, /options\.timeoutMs \|\| 20000/)
  assert.match(helper, /CEO_AGENT_REQUEST_TIMEOUT/)
})
