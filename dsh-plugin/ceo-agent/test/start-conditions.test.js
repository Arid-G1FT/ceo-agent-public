import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { getEventListeners } from 'node:events'
import { createServer } from 'node:http'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { Context } from '@deepseek-ai/cordis'
import { LlmRuntime } from '@deepseek-ai/dsh-llm'
import { apply } from '../index.js'
import { ordinaryDispatch } from '../routing.js'

const exec = { callId: 'native-request', signal: new AbortController().signal }
const request = {project_id: 'p'}
const recheck = {task_id:'inspection', attempt_id:'first', review_id:'old', message_id:'fresh', content:'门锁已核实。'}

async function fixture(t, options = {}) {
  const ctx = new Context(), calls = [], starts = [], agents = new Map()
  t.after(() => ctx.fiber.dispose())
  const root = {id:'root', model:{current:()=>({provider:'fixture',model:'model'})}}
  const child = {id:'ceo-l1-current', model:root.model, ctx:{tools:{restrict(){}}}}
  agents.set(root.id, root)
  ctx.provide('agents', agents)
  ctx.provide('workingDirectory', {ensure: async()=>options.workspace?options.workspace():process.cwd()})
  ctx.provide('subagents', {
    rootOf:agent=>agent, resolveMaxDepth:()=>1,
    async startActivation(spec) {
      starts.push(spec)
      if(options.activationUncertain)throw Error('activation did not return a result')
      agents.set(child.id,child)
      await ctx.serial('agent/created',{agent:child})
      options.onCreated?.(ctx,child)
      return {childId:child.id, messageId:'message', result:Promise.resolve({})}
    },
  })
  const command = {dispatch:true, check_before_start:true, project_id:'p', task_id:'inspection', dispatch_id:'d',
    attempt_id:null, child_id:child.id, phase:'worker', model:'model', title:'inspect', workspace:null, tools:['text'],
    charter:{read:[],write:[]}, ...options.command}
  const auto = ordinaryDispatch(ctx, async (action,payload,signal) => {
    calls.push({action,payload})
    if(action==='dispatch-next'){
      if(options.dispatchNext)return options.dispatchNext(payload,command)
      return {request_key:payload.request_key,...command}
    }
    if(action==='dispatch-ready'){
      options.onReady?.()
      if(options.readyUnavailable)throw Error('ready receipt lost')
      if(options.paused)throw Error('project paused')
      return {status:'READY',dispatch_id:options.wrongDispatch?'unrelated':'d',child_id:options.wrongChild?'other':child.id,
              attempt_id:options.wrongPredecessor?'unrelated':command.attempt_id}
    }
    if(action==='dispatch-not-started'){
      if(options.notStarted)return options.notStarted(payload)
      return {status:'NOT_STARTED',dispatch_id:payload.dispatch_id,child_id:payload.child_id}
    }
    if(action==='dispatch-observed'){
      if(options.withdrawn)throw Error('withdrawn')
      const receipt={status:'STARTED',dispatch_id:command.dispatch_id,child_id:child.id,model_step:'READY'}
      if(payload.send){
        const {send,...observation}=payload
        assert.deepEqual(observation,{...request,identity:{harness:'dsh',agent_id:'root',provider_session_id:'root'},
          dispatch_id:command.dispatch_id,child_id:child.id,message_id:'message'})
        const {operation,...binding}=send
        assert.ok(['begin','finish'].includes(operation))
        const sent={...receipt,message_id:'message',model_step:operation==='begin'?'READY':'CLOSED',
          send:{...binding,state:operation==='begin'?'HELD':'CLOSED'}}
        return options.send ? options.send(send,sent,signal) : sent
      }
      return options.observed ? options.observed(payload,receipt,signal) : receipt
    }
    if(action==='declare')return {capability_id:'cap'}
    if(action==='review')return {conclusion:payload.conclusion}
    throw Error('unexpected call')
  })
  return {ctx, auto, root, child, calls, starts, agents}
}

const tick = () => new Promise(resolve=>setImmediate(resolve))

for(const phase of ['worker','reviewer']) {
  test('late pause holds the original first step until explicit resume: '+phase, {timeout:6000}, async t => {
    const parent=new AbortController(), turn=new AbortController(), checks=[]
    t.after(()=>turn.abort())
    const follow_up=[{status:'UNANSWERED',collaboration_id:'issue',from_task:'A',to_task:'B'}]
    const messages=[{text:'original queued prompt'}]
    let step, entered=0, resumed=false
    const startStep=(ctx,agent)=>ctx.waterfall('agent/pre-step',{agent,signal:turn.signal,messages,modelSelection:agent.model.current()},async()=>{
      entered++
      return {kind:'enter',messages}
    })
    const {auto,root,child,ctx,calls,starts}=await fixture(t,{
      command:{phase,...(phase==='reviewer'?{review:{artifacts:[{content:'original'}],evidence:[]}}:{})},
      onCreated(ctx,agent){if(phase==='reviewer')step=startStep(ctx,agent)},
      observed(payload,receipt,signal){
        checks.push({payload,signal})
        return {...receipt,model_step:resumed?'READY':'PAUSED',follow_up}
      },
    })
    const result=await auto.next(root,request,{...exec,signal:parent.signal})
    assert.deepEqual(result,{status:'STARTED',dispatch_id:'d',child_id:child.id,model_step:'PAUSED',follow_up})
    parent.abort()
    step??=startStep(ctx,child)
    await tick()
    assert.equal(entered,0)
    assert.equal(starts[0].prompt[0].text.includes('UNANSWERED'),false)
    await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
    assert.equal(checks.length,1)
    resumed=true
    const decision=await step
    assert.equal(decision.kind,'enter')
    assert.equal(decision.messages,messages)
    assert.equal(entered,1)
    assert.equal(starts.length,1)
    assert.deepEqual(calls.map(c=>c.action),['dispatch-next','dispatch-ready','dispatch-observed','dispatch-observed'])
    assert.deepEqual(checks[1].payload,checks[0].payload)
    assert.equal(checks[1].payload.message_id,'message')
    assert.equal(checks[1].signal,turn.signal)
    await auto.child(child,'declare',{},exec)
  })
}

for(const phase of ['worker','reviewer']) {
  test('a pause after the parent receipt still holds the first model step: '+phase, {timeout:6000},async t=>{
    const turn=new AbortController(), paused=Promise.withResolvers()
    t.after(()=>turn.abort())
    let count=0,entered=0,resumed=false
    const {auto,root,child,ctx,calls,starts}=await fixture(t,{
      command:{phase,...(phase==='reviewer'?{review:{artifacts:[],evidence:[]}}:{})},
      observed(payload,receipt,signal) {
        if(++count===1)return receipt
        assert.equal(signal,turn.signal)
        if(!resumed)paused.resolve()
        return {...receipt,model_step:resumed?'READY':'PAUSED'}
      },
    })
    assert.equal((await auto.next(root,request,exec)).model_step,'READY')
    const step=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:turn.signal,modelSelection:child.model.current()},async()=>{entered++})
    const first=step()
    await Promise.race([first,paused.promise])
    await tick()
    assert.equal(entered,0)
    assert.equal(count,2)
    await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
    resumed=true
    await first
    assert.equal(entered,1)
    const observations=calls.filter(c=>c.action==='dispatch-observed')
    assert.deepEqual(observations,[observations[0],observations[0],observations[0]])
    assert.equal(starts.length,1)
    await step()
    assert.equal(entered,2)
    assert.equal(count,3)
  })
}

for(const fault of ['mismatched','cancelled','missing']) {
  test('a failed delayed first-step check stays closed: '+fault,async t=>{
    const turn=new AbortController()
    t.after(()=>turn.abort())
    let calls=0,entered=0
    const {auto,root,child,ctx}=await fixture(t,{
      observed(payload,receipt) {
        if(++calls===1)return receipt
        if(fault==='cancelled')turn.abort()
        if(fault==='missing')throw Error('receipt unavailable')
        return fault==='mismatched'?{...receipt,child_id:'other'}:receipt
      },
    })
    assert.equal((await auto.next(root,request,exec)).model_step,'READY')
    const step=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:turn.signal,modelSelection:child.model.current()},async()=>{entered++})
    await assert.rejects(step())
    await assert.rejects(step(),/unbound/)
    await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
    assert.equal(entered,0)
    assert.equal(calls,2)
  })
}

test('a paused step holds exactly one check and does not block unrelated work', {timeout:6000}, async t=>{
  const turn=new AbortController(), waiting=Promise.withResolvers(), release=Promise.withResolvers()
  t.after(()=>turn.abort())
  const other={dispatch:false,status:'WAITING_FOR_EVIDENCE',
    follow_up:[{status:'UNANSWERED',collaboration_id:'q',from_task:'A',to_task:'B'}]}
  let entered=0,observations=0
  const {auto,root,ctx,child,calls,starts}=await fixture(t,{
    dispatchNext:(p,c)=>p.project_id==='p'?{...c,request_key:p.request_key}:other,
    async observed(payload,receipt) {
      if(++observations===2){waiting.resolve();await release.promise}
      return observations<3?{...receipt,model_step:'PAUSED'}:receipt
    },
  })
  await auto.next(root,request,exec)
  const begin=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:turn.signal,modelSelection:child.model.current()},async()=>{entered++})
  const step=begin()
  await waiting.promise
  await assert.rejects(begin(),/unbound/)
  assert.deepEqual(await auto.next(root,{project_id:'other'},{...exec,callId:'other'}),other)
  assert.equal(observations,2)
  assert.equal(entered,0)
  release.resolve()
  await step
  assert.equal(entered,1)
  assert.equal(starts.length,1)
  const observed=calls.filter(c=>c.action==='dispatch-observed')
  assert.deepEqual(observed,[observed[0],observed[0],observed[0]])
  assert.equal(getEventListeners(turn.signal,'abort').length,0)
})

for(const stage of ['initial receipt','backoff','recheck']) {
  test('child cancellation interrupts the '+stage+' without entering a model', {timeout:4000}, async t=>{
    const turn=new AbortController(), waiting=Promise.withResolvers(), release=Promise.withResolvers()
    let entered=0,observations=0,step
    const {auto,root,ctx,child,calls,starts}=await fixture(t,{
      onCreated(ctx,agent) {
        step=ctx.waterfall('agent/pre-step',{agent,signal:turn.signal,modelSelection:agent.model.current()},async()=>{entered++})
      },
      async observed(payload,receipt,signal) {
        observations++
        if(stage==='initial receipt'||observations===2) {
          waiting.resolve(signal)
          await release.promise
        }
        return observations===1?{...receipt,model_step:'PAUSED'}:receipt
      },
    })
    const parent=auto.next(root,request,exec)
    if(stage==='initial receipt')await waiting.promise
    else await parent
    if(stage==='recheck')assert.equal(await waiting.promise,turn.signal)
    await tick()
    turn.abort()
    await assert.rejects(step,{name:'AbortError'})
    release.resolve()
    assert.equal((await parent).model_step,'PAUSED')
    await tick()
    assert.equal(getEventListeners(turn.signal,'abort').length,0)
    await assert.rejects(ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection:child.model.current()},async()=>{entered++}),/unbound/)
    assert.equal(entered,0)
    assert.equal(starts.length,1)
    assert.equal(observations,stage==='recheck'?2:1)
    assert.equal(calls.length,2+observations)
  })
}

test('preflight needs an exact observation and model permission, legacy launches retain their contract', async t=>{
  for(const change of [{status:'UNKNOWN'},{dispatch_id:'foreign'},{child_id:'foreign'},
                        {model_step:undefined},{model_step:'UNKNOWN'}]) {
    const {auto,root,ctx,child,calls}=await fixture(t,{observed:(_p,r)=>({...r,...change})})
    assert.deepEqual(await auto.next(root,request,exec),{status:'RESERVED_OUTCOME_UNKNOWN',dispatch_id:'d',retry:false})
    await assert.rejects(ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection:child.model.current()},async()=>assert.fail()),/unbound/)
    assert.equal(calls.length,3)
  }
  const {auto,root,ctx,child,calls}=await fixture(t,{
    command:{check_before_start:false},observed:()=>({status:'STARTED'}),
  })
  assert.deepEqual(await auto.next(root,request,exec),{status:'STARTED'})
  const decision=await ctx.waterfall('agent/pre-step',{agent:child,modelSelection:child.model.current()},async()=>({kind:'enter'}))
  assert.equal(decision.kind,'enter')
  assert.deepEqual(calls.map(c=>c.action),['dispatch-next','dispatch-observed'])
})

for(const fault of ['root replaced','child replaced','disconnect','missing permission','different dispatch']) {
  test('rechecking a paused seat fails closed on '+fault, {timeout:4000}, async t=>{
    let observations=0,entered=0
    const {auto,root,ctx,child,agents,starts}=await fixture(t,{
      observed(payload,receipt) {
        if(!observations++)return {...receipt,model_step:'PAUSED'}
        if(fault==='disconnect')throw Error('receipt unavailable')
        if(fault==='missing permission')return {...receipt,model_step:undefined}
        if(fault==='different dispatch')return {...receipt,dispatch_id:'foreign'}
        const changed=fault==='root replaced'?root:child
        agents.set(changed.id,{...changed})
        return receipt
      },
    })
    await auto.next(root,request,exec)
    const begin=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection:child.model.current()},async()=>{entered++})
    await assert.rejects(begin(),/unbound|receipt unavailable|not confirmed/)
    await assert.rejects(begin(),/unbound/)
    assert.equal(observations,2)
    assert.equal(starts.length,1)
    assert.equal(entered,0)
  })
}

for(const phase of ['worker','reviewer']) for(const queued of ['before','during']) {
  test('a queued first step never spends an in-flight parent READY: '+phase+' '+queued, {timeout:6000},async t=>{
    const turn=new AbortController(), held=Promise.withResolvers(), deliver=Promise.withResolvers()
    const paused=Promise.withResolvers(), checks=[], messages=[{text:'retained'}]
    t.after(()=>{turn.abort();deliver.resolve()})
    let step, entered=0, resumed=false
    const queue=(ctx,agent)=>ctx.waterfall('agent/pre-step',{agent,signal:turn.signal,messages,modelSelection:agent.model.current()},async()=>{
      entered++
      return messages
    })
    const {auto,root,ctx,child,starts}=await fixture(t,{
      command:{phase,...(phase==='reviewer'?{review:{artifacts:[],evidence:[]}}:{})},
      onCreated(ctx,agent){if(queued==='before')step=queue(ctx,agent)},
      async observed(payload,receipt,signal){
        checks.push({payload,signal})
        if(checks.length===1){held.resolve();await deliver.promise;return receipt}
        if(!resumed)paused.resolve()
        return {...receipt,model_step:resumed?'READY':'PAUSED'}
      },
    })
    const parent=auto.next(root,request,exec)
    await held.promise
    step??=queue(ctx,child)
    await tick()
    assert.equal(entered,0)
    deliver.resolve()
    assert.equal((await parent).model_step,'READY')
    await Promise.race([step,paused.promise])
    assert.equal(entered,0)
    await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
    resumed=true
    assert.equal(await step,messages)
    assert.equal(entered,1)
    assert.equal(starts.length,1)
    assert.deepEqual(checks.map(c=>c.payload),Array(3).fill(checks[0].payload))
    assert.deepEqual(checks.map(c=>c.signal),[exec.signal,turn.signal,turn.signal])
    await queue(ctx,child)
    assert.equal(entered,2)
    assert.equal(checks.length,3)
  })
}

test('cancelling an in-flight READY keeps that seat closed to child tools',async t=>{
  const held=Promise.withResolvers(), deliver=Promise.withResolvers(), turn=new AbortController()
  const {auto,root,ctx,child,calls}=await fixture(t,{
    async observed(_,receipt){held.resolve();await deliver.promise;return receipt},
  })
  const parent=auto.next(root,request,exec)
  await held.promise
  const step=ctx.waterfall('agent/pre-step',{agent:child,signal:turn.signal,modelSelection:child.model.current()},async()=>assert.fail())
  await tick()
  turn.abort()
  await assert.rejects(step,{name:'AbortError'})
  deliver.resolve()
  assert.equal((await parent).model_step,'READY')
  await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
  assert.equal(calls.length,3)
})

for(const change of ['model','provider','workspace','bound workspace','unavailable']) {
  test('a changed native route returns only the original preflight key: '+change,async t=>{
    const {content,...ref}=recheck
    const route={provider:'fixture',model:'model'}
    let workspace=process.cwd()
    const {auto,root,calls,starts}=await fixture(t,{
      workspace:()=>workspace,
      command:{attempt_id:'first',recheck:ref,supplement_id:ref.message_id},
      dispatchNext(p,c) {
        if(p.reconcile_dispatch_id)return {dispatch:false,status:'NOT_STARTED',dispatch_id:c.dispatch_id}
        if(change==='workspace')workspace+='-other'
        if(change==='model'||change==='provider')route[change]='other'
        if(change==='unavailable')root.model.current=()=>{throw Error('private route details')}
        return {...c,request_key:p.request_key,...(change==='bound workspace'?{workspace:'other'}:{})}
      },
    })
    root.model.current=()=>route
    const lost=await auto.next(root,{...request,recheck},exec)
    assert.deepEqual(lost,{status:'START_CHECK_UNCONFIRMED',dispatch_id:'d',retry:false})
    assert.deepEqual(calls.map(x=>x.action),['dispatch-next'])
    root.model.current=()=>({provider:'fixture',model:'model'})
    workspace=process.cwd()
    const confirmed=await auto.next(root,{...request,reconcile_dispatch_id:lost.dispatch_id},{...exec,callId:'fresh'})
    assert.deepEqual(confirmed,{dispatch:false,status:'NOT_STARTED',dispatch_id:'d'})
    assert.equal(calls[1].payload.reconcile_dispatch_id,'d')
    assert.equal(calls[1].payload.recheck,undefined)
    assert.equal(calls[1].payload.native_workspace,workspace)
    assert.equal(starts.length,0)
  })
}

for(const change of ['model','workspace']) {
  test('route change while checking cannot launch a stale reservation: '+change,async t=>{
    let workspace=process.cwd()
    const {auto,root,calls,starts}=await fixture(t,{
      workspace:()=>workspace,
      onReady(){
        if(change==='model')root.model.current=()=>({provider:'fixture',model:'other'})
        else workspace+='-other'
      },
    })
    assert.deepEqual(await auto.next(root,request,exec),{status:'NOT_STARTED',dispatch_id:'d',retry:false})
    assert.deepEqual(calls.map(x=>x.action),['dispatch-next','dispatch-ready','dispatch-not-started'])
    assert.equal(calls[2].payload.request_key,exec.callId)
    assert.equal(starts.length,0)
  })
}

test('a changed model cannot turn a foreign assignment or a live seat into a release',async t=>{
  for(const change of ['live','foreign']){
    const {auto,root,child,agents,calls,starts}=await fixture(t,{
      dispatchNext(p,c) {
        root.model.current=()=>({provider:'other',model:'other'})
        if(change==='live')agents.set(child.id,child)
        return {...c,request_key:change==='foreign'?'unrelated':p.request_key}
      },
    })
    await assert.rejects(auto.next(root,request,exec))
    assert.deepEqual(calls.map(x=>x.action),['dispatch-next'])
    assert.equal(starts.length,0)
  }
})

test('the host guide restores the approved route before explicit reconciliation',()=>{
  const registered=new Map()
  apply({tools:{register(tool){registered.set(tool.name,tool)}}})
  const guide=registered.get('ceo_agent_host').parameters.properties.payload.description
  assert.match(guide,/START_CHECK_UNCONFIRMED.*原项目原根会话.*原模型.*工作区.*reconcile_dispatch_id/)
})

test('root replacement before preflight preserves the exact unresolved reservation', async t=>{
  let replacement
  const {auto,root,agents,starts,calls}=await fixture(t,{
    dispatchNext(p,c) {
      if(p.reconcile_dispatch_id)return {dispatch:false,status:'NOT_STARTED',dispatch_id:c.dispatch_id}
      replacement={...root}
      agents.set(root.id,replacement)
      return {...c,request_key:p.request_key}
    },
  })
  const lost=await auto.next(root,request,exec)
  assert.deepEqual(lost,{status:'START_CHECK_UNCONFIRMED',dispatch_id:'d',retry:false})
  assert.deepEqual(calls.map(c=>c.action),['dispatch-next'])
  const reconciled=await auto.next(replacement,{...request,reconcile_dispatch_id:lost.dispatch_id},{...exec,callId:'new'})
  assert.equal(reconciled.status,'NOT_STARTED')
  assert.deepEqual(calls.map(c=>c.action),['dispatch-next','dispatch-next'])
  assert.equal(calls[1].payload.reconcile_dispatch_id,'d')
  assert.equal(starts.length,0)
})

test('the host guide distinguishes an in-flight inspection from a newly accepted report', ()=>{
  const registered=new Map()
  apply({tools:{register(tool){registered.set(tool.name,tool)}}})
  const guide=registered.get('ceo_agent_host').parameters.properties.payload.description
  assert.match(guide,/执行中.*待独审.*等待.*重新核对.*最近通过/)
  assert.match(guide,/报告未变.*原 message_id.*原文.*recheck/)
  assert.match(guide,/报告已换版.*不得.*改绑.*用户.*新报告.*重新补证.*新 dedupe_key.*新 message_id/)
})

test('the host guide keeps paused launches and unanswered questions separate from approvals', ()=>{
  const registered=new Map()
  apply({tools:{register(tool){registered.set(tool.name,tool)}}})
  const guide=registered.get('ceo_agent_host').parameters.properties.payload.description
  assert.match(guide,/STARTED.*model_step.*PAUSED.*不.*重派.*不.*自动恢复/)
  assert.match(guide,/follow_up.*UNANSWERED.*负责人跟进.*不自动采纳.*不另加本人审批/)
  assert.match(guide,/collaboration_id.*避免重复提醒/)
})

for (const reason of ['paused','wrongChild','wrongDispatch','readyUnavailable']) {
  test('a stale or mismatched check cannot start any native child: '+reason, async t => {
    const {auto,root,starts,calls} = await fixture(t, {[reason]:true})
    const result = await auto.next(root,request,exec)
    assert.equal(starts.length,0)
    assert.deepEqual(calls.map(c=>c.action), ['dispatch-next','dispatch-ready','dispatch-not-started'])
    assert.deepEqual(calls.at(-1).payload,{
      project_id:'p',dispatch_id:'d',child_id:'ceo-l1-current',request_key:exec.callId,
      identity:{harness:'dsh',agent_id:root.id,provider_session_id:root.id},
    })
    assert.deepEqual(result,{dispatch_id:'d',status:'NOT_STARTED',retry:false})
  })
}

test('a lost acknowledgement is replayed once on the next same-root project request', async t => {
  const requestKeys = new Set()
  const releaseKeys = new Set()
  const {auto,root,starts,calls,agents} = await fixture(t,{
    readyUnavailable:true,
    dispatchNext(payload,command) {
      if(payload.project_id!=='p' || payload.identity.agent_id!==root.id)return {dispatch:false,status:'NO_READY'}
      if(requestKeys.has(payload.request_key))return {dispatch:false,status:'ALREADY_RESERVED'}
      requestKeys.add(payload.request_key)
      return {request_key:payload.request_key,...command}
    },
    notStarted(payload) {
      if(!releaseKeys.has(payload.request_key)){
        releaseKeys.add(payload.request_key)
        throw Error('confirmation lost after release')
      }
      return {status:'NOT_STARTED',dispatch_id:payload.dispatch_id,child_id:payload.child_id}
    },
  })
  assert.equal((await auto.next(root,request,exec)).status,'START_CHECK_UNCONFIRMED')
  const initial = calls.at(-1)
  assert.equal(initial.action,'dispatch-not-started')
  assert.equal((await auto.next(root,{project_id:'other'},exec)).status,'NO_READY')
  const otherRoot = {...root,id:'another-root'}
  agents.set(otherRoot.id,otherRoot)
  assert.equal((await auto.next(otherRoot,request,exec)).status,'NO_READY')
  const reloadedRoot = {...root}
  agents.set(root.id,reloadedRoot)
  assert.equal((await auto.next(reloadedRoot,request,exec)).status,'ALREADY_RESERVED')
  agents.set(root.id,root)
  assert.deepEqual(calls.map(c=>c.action),['dispatch-next','dispatch-ready','dispatch-not-started',
    'dispatch-next','dispatch-next','dispatch-next'])
  assert.equal((await auto.next(root,request,exec)).status,'ALREADY_RESERVED')
  assert.deepEqual(calls.at(-2),initial)
  assert.equal(calls.at(-1).action,'dispatch-next')
  assert.equal((await auto.next(root,request,exec)).status,'ALREADY_RESERVED')
  assert.equal(calls.filter(c=>c.action==='dispatch-not-started').length,2)
  assert.equal(starts.length,0)
})

test('a mismatched receipt cannot free the next request until the exact receipt is available', async t => {
  let receipts = 0, dispatches = 0
  const {auto,root,calls,starts} = await fixture(t,{
    readyUnavailable:true,
    dispatchNext(payload,command) {
      dispatches++
      if(dispatches>1)return {dispatch:false,status:'NO_READY'}
      return {request_key:payload.request_key,...command}
    },
    notStarted(payload) {
      receipts++
      return {status:'NOT_STARTED',dispatch_id:receipts===1?'other':payload.dispatch_id,
        child_id:receipts===2?'other':payload.child_id}
    },
  })
  const first = await auto.next(root,request,exec)
  const secondExec = {...exec,callId:'second'}
  assert.deepEqual(await auto.next(root,request,secondExec),first)
  assert.equal(dispatches,1)
  assert.equal(receipts,2)
  assert.equal((await auto.next(root,request,{...exec,callId:'third'})).status,'NO_READY')
  const sent = calls.filter(c=>c.action==='dispatch-not-started')
  assert.equal(sent.length,3)
  assert.deepEqual(sent,[sent[0],sent[0],sent[0]])
  assert.equal(dispatches,2)
  assert.equal(starts.length,0)
})

test('changed prerequisites distinguish an exact new review from a paused order', async t => {
  for (const continuation of ['RECHECK','REWORK','RETRY']) {
    const {auto,root,starts} = await fixture(t, {
      readyUnavailable:true, notStarted: p => ({
        dispatch_id:p.dispatch_id,child_id:p.child_id,status:'NOT_STARTED',continuation,
      }),
    })
    assert.deepEqual(await auto.next(root,request,exec), {
      dispatch_id:'d',status:'NOT_STARTED',retry:false,continuation,
    })
    assert.equal(starts.length,0)
  }
})

test('reconciling a previous seat leaves an unrelated pending receipt alone', async t => {
  let receipts=0
  const old={dispatch:false,status:'NOT_STARTED',retry:false,dispatch_id:'previous',continuation:'RETRY'}
  const {auto,root,starts,calls}=await fixture(t,{
    dispatchNext:(p,c)=>p.reconcile_dispatch_id==='previous' ? old : {...c,request_key:p.request_key},
    readyUnavailable:true,
    notStarted:p=>{
      if(!receipts++)throw Error('offline')
      return {dispatch_id:p.dispatch_id,child_id:p.child_id,status:'NOT_STARTED'}
    },
  })
  assert.equal((await auto.next(root,request,exec)).status,'START_CHECK_UNCONFIRMED')
  const check=(id,callId)=>auto.next(root,{...request,reconcile_dispatch_id:id},{...exec,callId})
  assert.deepEqual(await check('previous','old'),old)
  assert.equal(receipts,1)
  assert.equal((await check('d','current')).status,'NOT_STARTED')
  assert.equal(receipts,2)
  assert.equal(calls.filter(c=>c.action==='dispatch-next').length,2)
  assert.equal(starts.length,0)
})

test('after reload only the Kernel may establish that preflight never succeeded', async t => {
  const reply = {dispatch:false,dispatch_id:'old',status:'NOT_STARTED',retry:false}
  const {auto,root,starts,calls} = await fixture(t, {
    dispatchNext:()=>reply,
  })
  const reconcile = {...request,reconcile_dispatch_id:'old'}
  await assert.rejects(auto.next(root,{...reconcile,recheck},exec))
  await assert.rejects(auto.next(root,{...reconcile,child_id:'foreign'},exec))
  assert.equal(calls.length,0)
  assert.deepEqual(await auto.next(root,reconcile,exec),reply)
  assert.equal(calls.length,1)
  assert.equal(calls[0].payload.reconcile_dispatch_id,'old')
  assert.equal(calls[0].payload.require_preflight,true)
  assert.equal(starts.length,0)
})

test('a reconciliation response cannot trigger a native launch', async t => {
  const {auto,root,starts} = await fixture(t)
  await assert.rejects(auto.next(root,{...request,reconcile_dispatch_id:'old'},exec))
  assert.equal(starts.length,0)
})

test('a late acknowledgement returns the changed route before selecting other work', async t => {
  let calls = 0
  const {auto,root,starts} = await fixture(t, {
    readyUnavailable:true, notStarted: p => {
      if(!calls++)throw Error('temporarily unavailable')
      return {dispatch_id:p.dispatch_id,child_id:p.child_id,status:'NOT_STARTED',continuation:'RECHECK'}
    },
  })
  const lost = await auto.next(root,request,exec)
  assert.equal(lost.status,'START_CHECK_UNCONFIRMED')
  const later = await auto.next(root,request,{...exec,callId:'reconcile'})
  assert.deepEqual(later,{dispatch_id:'d',status:'NOT_STARTED',retry:false,continuation:'RECHECK'})
  assert.equal(starts.length,0)
})

test('a reservation from another project or request is never reported as unstarted', async t => {
  for(const command of [{project_id:'other'},{request_key:'another-request'}]){
    const {auto,root,calls,starts} = await fixture(t,{command,readyUnavailable:true})
    await assert.rejects(auto.next(root,request,exec),/reserved project|request key/)
    assert.deepEqual(calls.map(c=>c.action),['dispatch-next'])
    assert.equal(starts.length,0)
  }
})

test('withdrawal during creation prevents a model step and child commands', async t => {
  const {auto,ctx,root,child,starts,calls} = await fixture(t,{withdrawn:true})
  assert.equal((await auto.next(root,request,exec)).status,'RESERVED_OUTCOME_UNKNOWN')
  assert.equal(starts.length,1)
  assert.deepEqual(calls.map(c=>c.action), ['dispatch-next','dispatch-ready','dispatch-observed'])
  await assert.rejects(auto.child(child,'declare',{},exec), /no retained/)
  let next = false
  await assert.rejects(ctx.serial('agent/pre-step',{agent:child},()=>{next=true}), /unbound/)
  assert.equal(next,false)
})

for(const reason of ['activationUncertain','withdrawn']){
  test('only an explicit new dispatch is sent after activation has been called: '+reason, async t => {
    let dispatches = 0
    const {auto,root,starts,calls} = await fixture(t,{
      [reason]:true,
      dispatchNext(payload,command){
        if(dispatches++)return {dispatch:false,status:'ALREADY_RESERVED'}
        return {request_key:payload.request_key,...command}
      },
    })
    assert.equal((await auto.next(root,request,exec)).status,'RESERVED_OUTCOME_UNKNOWN')
    const sequence = ['dispatch-next','dispatch-ready',...(reason==='withdrawn'?['dispatch-observed']:[])]
    assert.deepEqual(calls.map(c=>c.action),sequence)
    assert.equal((await auto.next(root,request,{...exec,callId:'next'})).status,'ALREADY_RESERVED')
    assert.deepEqual(calls.map(c=>c.action),[...sequence,'dispatch-next'])
    assert.equal(starts.length,1)
  })
}

test('a recheck names the original inspection and carries no release authority', async t => {
  const {content,...ref} = recheck
  const {auto,root,calls,starts} = await fixture(t,{command:{attempt_id:'first',recheck:ref,supplement_id:ref.message_id}})
  for(const extra of [{approved:true},{retry_task_id:'other'},{recheck:{...recheck,approved:true}}]){
    await assert.rejects(auto.next(root,{...request,recheck,...extra},exec))
  }
  assert.equal(calls.length,0)
  assert.equal((await auto.next(root,{...request,recheck},exec)).status,'STARTED')
  assert.deepEqual(calls[0].payload.recheck,recheck)
  assert.equal(starts[0].prompt[0].text.includes(content),false)
  assert.match(starts[0].prompt[0].text,/supplement/)
})

test('a new note still names the accepted report when a more recent recheck failed', async t => {
  const {content,...ref} = recheck
  const command = {attempt_id:'last-failed', recheck:ref, supplement_id:ref.message_id}
  const {auto,root,calls,starts} = await fixture(t,{command})
  assert.equal((await auto.next(root,{...request,recheck},exec)).status,'STARTED')
  assert.deepEqual(calls.map(c=>c.action), ['dispatch-next','dispatch-ready','dispatch-observed'])
  assert.equal(starts.length,1)
  assert.equal(starts[0].prompt[0].text.includes(content),false)
})

test('the native recheck must match both the accepted report and the active reservation', async t => {
  const {content,...ref} = recheck
  for (const override of [{recheck:{...ref,attempt_id:'unrelated'}}, {check_before_start:false},
                          {attempt_id:null}, {supplement_id:'other'}]) {
    const command = {attempt_id:'last-failed', recheck:ref, supplement_id:ref.message_id, ...override}
    const {auto,root,starts} = await fixture(t,{command})
    await assert.rejects(auto.next(root,{...request,recheck},exec),/inspection scope changed/)
    assert.equal(starts.length,0)
  }
  const {auto,root,starts} = await fixture(t,{
    command:{attempt_id:'last-failed',recheck:ref,supplement_id:ref.message_id},wrongPredecessor:true})
  assert.equal((await auto.next(root,{...request,recheck},exec)).status,'NOT_STARTED')
  assert.equal(starts.length,0)
})

test('only the independently assigned reviewer can submit the additional proof', async t => {
  const review = {attempt_id:'a', evidence:[{evidence_id:'e'}], artifacts:[],
    start_conditions:[{condition_id:'c', requirement:'门锁核实后才能拟稿。'}]}
  const {auto,root,child,calls,starts} = await fixture(t,{command:{phase:'reviewer',review}})
  assert.equal((await auto.next(root,request,exec)).status,'STARTED')
  assert.match(starts[0].prompt[0].text,/confirmed_conditions/)
  await auto.child(child,'declare',{},exec)
  const proof = {c:{evidence_id:'e',quote:'门锁已核实。'}}
  const body = {conclusion:'PASSED',confirmed_conditions:proof}
  await assert.rejects(auto.child(child,'review',{...body,identity:'self'},exec))
  await auto.child(child,'review',body,exec)
  assert.deepEqual(calls.at(-1).payload.confirmed_conditions,proof)
  assert.equal(calls.at(-1).payload.identity.agent_id,child.id)
  assert.deepEqual(calls.at(-1).payload.evidence_refs,['e'])
})

test('a reviewer returns an incomplete report without confirming a verified start condition', async t => {
  const review = {attempt_id:'a', evidence:[{evidence_id:'e'}],
    artifacts:[{name:'inspection.txt',content:'门锁已核实。'}],
    start_conditions:[{condition_id:'c', requirement:'门锁核实后才能拟稿。'}]}
  const {auto,root,child,calls,starts} = await fixture(t,{command:{phase:'reviewer',review}})
  assert.equal((await auto.next(root,request,exec)).status,'STARTED')
  const prompt = starts[0].prompt[0].text
  assert.match(prompt,/Include confirmed_conditions[^.]*only when the whole report is PASSED with no unverified items or blocking findings/)
  assert.match(prompt,/For any other conclusion[^.]*omit confirmed_conditions and submit the actual findings and unverified items/)
  await auto.child(child,'declare',{},exec)
  const findings = [{severity:'high',reason:'核查报告缺少必填记录。'}]
  const unverified = ['未见值班记录。']
  const body = {conclusion:'CHANGES_REQUESTED',findings,unverified}
  assert.deepEqual(await auto.child(child,'review',body,exec),{conclusion:'CHANGES_REQUESTED'})
  assert.equal(calls.at(-1).action,'review')
  assert.deepEqual(calls.at(-1).payload.findings,findings)
  assert.deepEqual(calls.at(-1).payload.unverified,unverified)
  assert.deepEqual(calls.at(-1).payload.evidence_refs,['e'])
  assert.equal(Object.hasOwn(calls.at(-1).payload,'confirmed_conditions'),false)
})

test('the registered host tool describes evidence provenance and keeps rollback adapter-only', async () => {
  const registered = new Map()
  apply({tools:{register(tool){registered.set(tool.name,tool)}}})
  const host = registered.get('ceo_agent_host')
  const guide = host.parameters.properties.payload.description
  assert.match(guide,/send 和 recheck 均使用 waiting 的 source_task_id、attempt_id、review_id/)
  assert.match(guide,/最近通过独立复核的报告/)
  assert.match(guide,/整份报告结论为 PASSED、没有未核实项和阻断性发现时[^。]*confirmed_conditions/)
  assert.match(guide,/退回报告[^。]*省略该字段[^。]*照实提交 findings 和 unverified/)
  assert.match(guide,/失败尝试/)
  assert.match(guide,/重派前身由 Kernel 决定/)
  assert.match(guide,/NOT_STARTED[^。]*明确恢复[^。]*dispatch-next \{project_id\}/)
  assert.match(guide,/START_CHECK_UNCONFIRMED.*reconcile_dispatch_id/)
  assert.match(guide,/RECHECK.*recheck.*REWORK.*rework/)
  assert.match(guide,/RETRY[^。]*retry_task_id[^。]*retry_attempt_id/)
  assert.match(guide,/不得重发 recheck[^。]*rework/)
  assert.match(guide,/启动结果不明[^。]*不得重派/)
  assert.doesNotMatch(guide,/dispatch-not-started/)
  await assert.rejects(host.execute({action:'dispatch-not-started',payload:'{}'},exec),/adapter only/)
})

for (const [name, expected] of [
  ['already confirmed', /撤回.{0,30}先登记.{0,30}不要.{0,15}派工/],
  ['no waiting entry', /没有对应 waiting.{0,30}ceo_agent_tasks.{0,30}ceo_agent_attempt.{0,36}PASSED/],
  ['after a subsequent change', /未启动.{0,10}前提又变化.{0,42}reconcile_dispatch_id.{0,30}最新.{0,10}continuation/],
]) {
  test('the host guide explains how to handle an inspection change: '+name, () => {
    const registered = new Map()
    apply({tools:{register(tool){registered.set(tool.name,tool)}}})
    const host = registered.get('ceo_agent_host')
    assert.match(host.parameters.properties.payload.description,expected)
  })
}

test('the adapter helper posts only the reservation identity and original request key', async t => {
  const calls = []
  const receipt = {status:'NOT_STARTED',dispatch_id:'d',child_id:'ceo-l1-current'}
  const server = createServer(async (req,res) => {
    let raw = ''
    for await (const chunk of req) raw += chunk
    calls.push({method:req.method,url:req.url,body:JSON.parse(raw)})
    res.end(JSON.stringify(receipt))
  })
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
  t.after(()=>new Promise(resolve=>server.close(resolve)))
  const helper = fileURLToPath(new URL('../scripts/ceo_agent.py',import.meta.url))
  const body = {identity:{harness:'dsh',agent_id:'root',provider_session_id:'root'},request_key:exec.callId,
    dispatch_id:receipt.dispatch_id,child_id:receipt.child_id}
  const {stdout} = await promisify(execFile)(process.env.CEO_AGENT_PYTHON || 'python',
    [helper,'host','dispatch-not-started','--payload',JSON.stringify({project_id:'p',...body})],{
      env:{...process.env,CEO_AGENT_BASE_URL:`http://127.0.0.1:${server.address().port}`},
    })
  assert.deepEqual(JSON.parse(stdout),receipt)
  assert.deepEqual(calls,[{method:'POST',url:'/api/v2/host/projects/p/dispatch-not-started',body}])
})

const originalRoute = {provider:'fixture',model:'model',reasoningEffort:'high'}
const nativeRoute = {provider:'fixture',model:'model',reasoning_effort:'high'}

for (const phase of ['worker','reviewer']) {
  const command = {phase,attempt_id:'last',...(phase==='reviewer'?{review:{artifacts:[{content:'original'}],evidence:[]}}:{})}
  const retry = phase==='worker' ? {...request,retry_task_id:'inspection',retry_attempt_id:'last'}
    : {...request,recover_reviewer_dispatch_id:'old',recover_reviewer_child_id:'ceo-l1-old',recover_reviewer_attempt_id:'last'}

  test('pause at reservation cannot activate or enter a model: '+phase,async t=>{
    const {auto,root,starts,calls}=await fixture(t,{command,paused:true})
    const stopped=await auto.next(root,retry,exec)
    assert.equal(stopped.status,'NOT_STARTED')
    assert.equal(starts.length,0)
    assert.deepEqual(calls.map(c=>c.action),['dispatch-next','dispatch-ready','dispatch-not-started'])
  })

  for (const field of ['provider','model','reasoningEffort']) for (const when of ['captured','waiting']) {
    test('original '+phase+' route is required after a '+when+' '+field+' change', {timeout:5000}, async t=>{
      let count=0,entered=0
      const selected={...originalRoute}
      const {auto,root,child,ctx,calls,starts}=await fixture(t,{
        command,
        observed(_,receipt) {
          if(++count===1)return {...receipt,model_step:'PAUSED'}
          if(when==='waiting')selected[field]='changed'
          return receipt
        },
      })
      root.model={current:()=>({...originalRoute})}
      child.model={current:()=>({...selected})}
      assert.equal((await auto.next(root,retry,exec)).model_step,'PAUSED')
      // A request can already have captured a different route, even if current() changed back.
      const captured=when==='captured'?{...selected,[field]:'changed'}:{...selected}
      const step=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection:captured},async()=>{entered++})
      await assert.rejects(step(),/route/)
      await assert.rejects(step(),/unbound/)
      await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
      assert.equal(entered,0)
      assert.equal(starts.length,1)
      assert.deepEqual(starts[0].agentOptions,originalRoute)
      assert.deepEqual(calls[0].payload.native_route,nativeRoute)
      assert.ok(!calls.some(c=>c.action==='dispatch-not-started'))
    })
  }

  test('a subsequent paused step retains the same '+phase+' and refuses a route switch', {timeout:5000},async t=>{
    let paused=false,count=0,entered=0
    const held=Promise.withResolvers()
    const {auto,root,child,ctx,calls,starts}=await fixture(t,{
      command:{...command,native_route:nativeRoute},
      observed(payload,receipt) {
        count++
        if(paused)held.resolve()
        return {...receipt,model_step:paused?'PAUSED':'READY'}
      },
    })
    const selected={...originalRoute}
    root.model={current:()=>({...originalRoute})}
    child.model={current:()=>({...selected})}
    await assert.rejects(auto.next(root,{...retry,native_route:nativeRoute},exec))
    assert.equal((await auto.next(root,retry,exec)).model_step,'READY')
    const step=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection:{...selected}},async()=>{entered++})
    await step()
    assert.equal(entered,1)
    paused=true
    const second=step()
    await Promise.race([held.promise,second])
    assert.equal(entered,1)
    // Only the parent's current choice changes. A queued child keeps its original route.
    root.model.current=()=>({...originalRoute,provider:'other'})
    paused=false
    await second
    assert.equal(entered,2)
    assert.equal(count,4)
    selected.provider='different'
    await assert.rejects(step(),/route/)
    assert.equal(entered,2)
    assert.equal(starts.length,1)
    assert.ok(calls.filter(c=>c.action==='dispatch-observed').every(c=>c.payload.message_id==='message'))
  })
}

for(const fault of ['no selection','no current','lookup failure']) {
  test('an unverifiable first native model route stays closed: '+fault,async t=>{
    const {auto,root,child,ctx,starts}=await fixture(t)
    assert.equal((await auto.next(root,request,exec)).status,'STARTED')
    const modelSelection=fault==='no selection'?undefined:child.model.current()
    if(fault==='no current')child.model={}
    if(fault==='lookup failure')child.model={current(){throw Error('sensitive internal details')}}
    let entered=0
    const step=()=>ctx.waterfall('agent/pre-step',{agent:child,signal:exec.signal,modelSelection},async()=>{entered++})
    await assert.rejects(step(),error=>/route/.test(error.message) && !error.message.includes('sensitive'))
    assert.equal(entered,0)
    assert.equal(starts.length,1)
  })
}

test('a provider change cannot use the original native declaration',async t=>{
  const {auto,root,child,calls}=await fixture(t)
  await auto.next(root,request,exec)
  child.model={current:()=>({model:'model',provider:'other'})}
  await assert.rejects(auto.child(child,'declare',{},exec),/route/)
  assert.equal(calls.filter(c=>c.action==='declare').length,0)
})

for(const phase of ['worker','reviewer']) for(const pauseAt of ['control','late receipt','prepare','cancel','route']) {
  test('final adapter check after asynchronous preparation: '+phase+' '+pauseAt, {timeout:5000}, async t=>{
    const turn=new AbortController(), signal=turn.signal, held=Promise.withResolvers()
    t.after(()=>turn.abort())
    const observations=[],sent=[]
    let paused=false
    const {auto,root,child,ctx,starts}=await fixture(t,{
      command:{phase,native_route:{provider:'fixture',model:'model'},
        ...(phase==='reviewer'?{review:{artifacts:[],evidence:[]}}:{})},
      async observed(payload,receipt) {
        observations.push(payload)
        const model_step=paused?'PAUSED':'READY'
        if(observations.length===2 && pauseAt==='late receipt'){
          await tick()
          paused=true
        }
        if(model_step==='PAUSED')held.resolve()
        return {...receipt,model_step}
      },
    })
    await ctx.plugin(LlmRuntime)
    ctx.llm.registerAdapter(['fixture'],{
      providerInfo:id=>({id,name:'Local counter'}),providerRetryPolicy:()=>undefined,
      async prepareCall(provider,id){
        await tick()
        if(['prepare','route','cancel'].includes(pauseAt))paused=true
        return {model:{provider,id,name:id},async *stream(options){
          sent.push({paused,id:options.sessionId})
          yield {type:'finish',reason:{kind:'stop'}}
        }}
      },
    })
    assert.equal((await auto.next(root,request,exec)).model_step,'READY')
    const modelSelection=child.model.current(),messages=[{role:'user',content:[{type:'text',text:'fixture'}]}]
    const decision=await ctx.waterfall('agent/pre-step',{agent:child,signal,modelSelection,messages},
      async()=>({kind:'enter',messages}))
    assert.equal(decision.kind,'enter')
    const prepared=await ctx.llm.prepareCall(modelSelection,signal)
    const pending=(async()=>{
      for await(const chunk of prepared.stream({...prepared.config,messages,sessionId:child.id,signal})){
        assert.equal(chunk.reason.kind,'stop')
      }
    })()
    if(pauseAt!=='control'){
      await Promise.race([held.promise,pending])
      assert.deepEqual(sent,[])
      await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
      if(pauseAt==='route')child.model={current:()=>({...modelSelection,provider:'changed'})}
      if(pauseAt==='cancel')turn.abort()
      paused=false
    }
    if(pauseAt==='cancel'||pauseAt==='route'){
      await assert.rejects(pending,pauseAt==='cancel'?{name:'AbortError'}:/route/)
      assert.deepEqual(sent,[])
    } else {
      await pending
      assert.deepEqual(sent,[{paused:false,id:child.id}])
    }
    assert.equal(starts.length,1)
    assert.ok(observations.length>=3)
    assert.deepEqual(observations,Array(observations.length).fill(observations[0]))
  })
}

for(const phase of ['worker','reviewer']) for(const fault of ['late','cancel','mismatch','legacy','failure','empty','retry','unconfirmed','lost begin']){
  test('ordinary send handshake: '+phase+' '+fault, {timeout:5000}, async t=>{
    const turn=new AbortController(), signal=turn.signal,events=[],sends=[]
    t.after(()=>turn.abort())
    let count=0,paused=false,failures=0,entries=0
    const {auto,root,child,ctx,starts}=await fixture(t,{
      command:{phase,native_route:{provider:'fixture',model:'model'},
        ...(phase==='reviewer'?{review:{artifacts:[],evidence:[]}}:{})},
      observed(payload,receipt){
        if(++count===3 && fault==='late')paused=true
        return {...receipt,model_step:paused && count>3?'PAUSED':'READY'}
      },
      async send(send,receipt,callSignal){
        sends.push(send)
        const {operation,...identity}=send
        assert.equal(identity.host_pid,process.pid)
        events.push(operation)
        if(operation==='finish'){
          assert.equal(callSignal?.aborted??false,false)
          const begin=sends.find(s=>s.operation==='begin' && s.generation===identity.generation)
          assert.deepEqual(begin,{...identity,operation:'begin'})
          if((fault==='unconfirmed' && failures++<2) || (fault==='retry' && failures++===0))throw Error('receipt lost')
          return receipt
        }
        assert.equal(callSignal,signal)
        await tick()
        if(paused){
          paused=false
          events.push('resume')
          return {...receipt,model_step:'PAUSED',send:{...receipt.send,state:'PAUSED'}}
        }
        if(fault==='cancel')turn.abort()
        if(fault==='legacy')return {...receipt,send:undefined}
        if(fault==='mismatch')return {...receipt,send:{...receipt.send,send_id:'old'}}
        if(fault==='lost begin')throw Error('begin not confirmed')
        return receipt
      },
    })
    await auto.next(root,request,exec)
    const selection=child.model.current()
    await ctx.waterfall('agent/pre-step',{agent:child,signal,modelSelection:selection},async()=>({kind:'enter'}))
    const stream=()=>ctx.waterfall('llm/stream',{sessionId:child.id,signal,...selection},async function*(){
      events.push('opening')
      await tick()
      entries++
      events.push(paused?'paused entry':'adapter')
      if(fault==='failure')throw Error('downstream failed')
      if(fault==='empty')return
      yield {type:'text-delta',index:0,text:'offline'}
      yield {type:'finish',reason:{kind:'stop'}}
    })
    const run=async()=>{for await(const chunk of stream())events.push(chunk.type)}
    if(['cancel','mismatch','legacy','lost begin'].includes(fault)){
      await assert.rejects(run())
      assert.equal(entries,0)
      assert.deepEqual(events,['begin','finish'])
      await assert.rejects(auto.child(child,'declare',{},exec),/no retained/)
    } else if(fault==='unconfirmed'){
      await assert.rejects(run(),/send/)
      assert.equal(entries,1)
      assert.deepEqual(events,['begin','opening','adapter','finish','finish'])
      await assert.rejects(run())
      assert.equal(entries,1)
      const report=await auto.next(root,{project_id:'p',reconcile_dispatch_id:'d'},{...exec,callId:'reconcile'})
      assert.deepEqual(report,{dispatch:false,dispatch_id:'d',status:'SEND_CLOSED',retry:false})
      assert.deepEqual(sends.slice(1),[sends[1],sends[1],sends[1]])
      await assert.rejects(run())
      assert.equal(entries,1)
    } else if(fault==='failure' || fault==='empty'){
      if(fault==='failure')await assert.rejects(run(),/downstream failed/)
      else await run()
      assert.deepEqual(events,['begin','opening','adapter','finish'])
    } else {
      await run()
      assert.equal(entries,1)
      assert.deepEqual(events,[...(fault==='late'?['begin','resume']:[]),'begin','opening','adapter','finish',
        ...(fault==='retry'?['finish']:[]),'text-delta','finish'])
      if(fault==='late'){
        assert.notEqual(sends[0].send_id,sends[1].send_id)
        assert.equal(sends[1].generation,sends[0].generation+1)
      }
    }
    assert.equal(starts.length,1)
  })
}

test('an abandoned begin cannot use its delayed grant after the exact close', {timeout:5000}, async t=>{
  const turn=new AbortController(),signal=turn.signal,held=Promise.withResolvers(),deliver=Promise.withResolvers()
  t.after(()=>turn.abort())
  const events=[]
  const {auto,root,child,ctx}=await fixture(t,{
    command:{native_route:{provider:'fixture',model:'model'}},
    async send(send,receipt) {
      events.push(send.operation)
      if(send.operation==='begin'){
        held.resolve(send)
        await deliver.promise
        events.push('late grant')
      }else{
        const original=await held.promise
        assert.deepEqual(send,{...original,operation:'finish'})
      }
      return receipt
    },
  })
  await auto.next(root,request,exec)
  const modelSelection=child.model.current()
  await ctx.waterfall('agent/pre-step',{agent:child,signal,modelSelection},async()=>({kind:'enter'}))
  const run=async()=>{
    const value=ctx.waterfall('llm/stream',{sessionId:child.id,signal,...modelSelection},async function*(){
      events.push('adapter')
      yield {type:'finish',reason:{kind:'stop'}}
    })
    for await(const chunk of value)events.push(chunk.type)
  }
  const attempt=run()
  await held.promise
  turn.abort()
  await assert.rejects(attempt,{name:'AbortError'})
  assert.deepEqual(events,['begin','finish'])
  deliver.resolve()
  await tick()
  await assert.rejects(run())
  assert.deepEqual(events,['begin','finish','late grant'])
})
