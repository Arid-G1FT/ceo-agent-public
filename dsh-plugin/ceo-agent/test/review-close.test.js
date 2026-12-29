import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Context } from '@deepseek-ai/cordis'
import { SessionStore } from '@deepseek-ai/dsh-session'
import { ToolsService, defineTool } from '@deepseek-ai/dsh-tools'
import * as native from '@deepseek-ai/dsh-tool-executor-native'
import { ordinaryDispatch } from '../routing.js'

for (const conclusion of ['PASSED', 'UNVERIFIED']) {
  test('a recorded independent review ends only its own DSH turn: ' + conclusion, async t => {
    const ctx = new Context(), signal = new AbortController().signal
    t.after(() => ctx.fiber.dispose())
    ctx.provide('systemPrompt', {tools(){}})
    await ctx.plugin(SessionStore)
    await ctx.plugin(ToolsService)
    await ctx.plugin(native)
    const route = {provider:'fixture', model:'fixture'}
    const root = {id:'root', model:{current:()=>route}, session:ctx.sessions.create('root'), ctx}
    const id = 'ceo-l1-reviewer'
    const child = {id, model:root.model, session:ctx.sessions.create(id), ctx:{tools:{restrict(){}}}}
    const agents = new Map([[root.id,root]])
    ctx.provide('agents', agents)
    ctx.provide('workingDirectory', {ensure:async()=>process.cwd()})
    ctx.provide('subagents', {rootOf:()=>root, resolveMaxDepth:()=>1, async startActivation() {
      agents.set(id,child)
      await ctx.serial('agent/created',{agent:child})
      return {childId:id,messageId:'message',result:Promise.resolve({})}
    }})
    const receipt = {review_id:'record',attempt_id:'a',reviewer_type:'HOST_INDEPENDENT',
      status:'AI_REVIEWED',conclusion,unverified:conclusion==='PASSED'?[]:['missing date']}
    let response
    const auto = ordinaryDispatch(ctx, async action => {
      if (action==='dispatch-next') return {dispatch:true,project_id:'p',dispatch_id:'d',child_id:id,
        phase:'reviewer',model:'fixture',workspace:null,tools:['text'],review:{attempt_id:'a',evidence:[]}}
      if (action==='dispatch-observed') return {status:'STARTED'}
      if (action==='declare') return {capability_id:'cap'}
      if (action==='review' && response) return response
      throw Error('review rejected')
    })
    await auto.next(root,{project_id:'p'},{callId:'dispatch',signal})
    ctx.tools.register(defineTool({
      name:'ceo_agent_host',description:'native reviewer',parameters:{action:{type:'string',required:true}},
      output:{schema:{type:'object',additionalProperties:true},render:(_,value)=>[{type:'text',text:JSON.stringify(value)}]},
      execute:({action},exec)=>auto.child(exec.agent,action,action==='declare'?{}:
        {conclusion,findings:[],unverified:receipt.unverified},exec),
    }))
    const toolSet = await ctx.tools.resolve({agent:child,signal,model:route})
    t.after(() => toolSet.dispose())
    let count = 0
    async function run(action) {
      const batch = await ctx.tools.execute({agent:child,signal,toolSet,calls:[{type:'tool-call',
        name:'ceo_agent_host',id:'call-'+(++count),arguments:JSON.stringify({action})}]})
      const result = batch.results[0].result
      assert.equal(batch.concluded,result.concludesTurn===true)
      return result
    }
    const declaration = await run('declare')
    assert.equal(declaration.isError,false)
    assert.equal(declaration.concludesTurn,undefined)
    const rejected = await run('review')
    assert.equal(rejected.isError,true)
    assert.equal(rejected.concludesTurn,undefined)
    for (const invalid of [{attempt_id:'another'}, {review_id:''}, {reviewer_type:'AGENT_SELF_REVIEW'},
                           {status:'PENDING'}, {conclusion:'UNKNOWN'}]) {
      response = {...receipt,...invalid}
      assert.equal((await run('review')).concludesTurn,undefined)
    }
    response = receipt
    const saved = await run('review')
    assert.equal(saved.isError,false)
    assert.deepEqual(saved.value,receipt)
    assert.equal(saved.concludesTurn,true)
  })
}
