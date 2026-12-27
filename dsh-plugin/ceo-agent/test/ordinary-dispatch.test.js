import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,mkdirSync,rmSync,realpathSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Context} from '@deepseek-ai/cordis'
import {SessionStore} from '@deepseek-ai/dsh-session'
import {ToolsService,defineTool} from '@deepseek-ai/dsh-tools'
import * as native from '@deepseek-ai/dsh-tool-executor-native'
import {ordinaryDispatch} from '../routing.js'

test('actual native ToolsService calls select Kernel intent, deny copied root or child role and do not repeat spawn', async () => {
  const ctx=new Context(), signal=new AbortController().signal, agents=new Map(), calls=[], starts=[]
  const id='ceo-l1-reserved-child', rootId='root'
  let reserved=false, reviewReady=false, registryFault=false, nativeWrites=0
  const workspace=realpathSync(mkdtempSync(join(tmpdir(),'ceo-l1-native-test-')));mkdirSync(join(workspace,'src'))
  ctx.provide('systemPrompt',{tools:()=>{}})
  try {
    await ctx.plugin(SessionStore);await ctx.plugin(ToolsService);await ctx.plugin(native)
    const root={id:rootId,session:ctx.sessions.create(rootId),ctx,model:{current:()=>({provider:'fixture',model:'fixture'})}}
    agents.set(rootId,root)
    ctx.provide('agents',{get:id=>{if(registryFault && id==='ceo-l1-missing')throw Error('registry unavailable');return agents.get(id)}})
    ctx.provide('workingDirectory',{ensure:async()=>workspace})
    const child={id,session:ctx.sessions.create(id),ctx:{tools:{restrict:filter=>{child.filter=filter}}},model:root.model}
    const reviewer={id:'ceo-l1-reviewer',session:ctx.sessions.create('ceo-l1-reviewer'),ctx:{tools:{restrict:()=>{}}},model:root.model}
    ctx.provide('subagents',{rootOf:a=>a===root?root:root,resolveMaxDepth:()=>1,
      async startActivation(spec){starts.push(spec);const agent=spec.childId===reviewer.id?reviewer:child;agents.set(agent.id,agent);await ctx.serial('agent/created',{agent});
        return {childId:agent.id,messageId:'native-message',result:Promise.resolve({})}}})
    const auto=ordinaryDispatch(ctx,async(action,payload)=>{
      calls.push({action,payload})
      if(action==='dispatch-next') {
        if(reviewReady){reviewReady=false;return {dispatch:true,project_id:'p',task_id:'t',dispatch_id:'review-reservation',child_id:reviewer.id,
          phase:'reviewer',role_profile:'independent_reviewer',model:'fixture',title:'task',description:'fixture',responsibility:{},
          charter:{read:['src'],write:[]},workspace,tools:['text'],review:{attempt_id:'a',artifacts:[],evidence:[]}}}
        if(reserved)return {dispatch:false,status:'ALREADY_RESERVED'}
        reserved=true
        return {dispatch:true,project_id:'p',task_id:'t',dispatch_id:'reservation',child_id:id,phase:'worker',role_profile:'workflow_worker',
          model:'fixture',title:'task',description:'fixture',responsibility:{},charter:{read:['src'],write:['src']},workspace,tools:['files','text'],review:null}
      }
      if(action==='dispatch-observed')return {status:'STARTED',child_id:id}
      if(action==='declare')return {capability_id:'child-cap'}
      if(action==='claim')return {attempt_id:'a',identity:payload.identity,lease_id:'l',fencing_token:'f',
        task_input:{description:'fixture assignment'},stop_conditions:['cancelled'],
        upstream_artifacts:[{artifact_id:'old',version:'1',name:'note.txt',sha256:'a'.repeat(64)}]}
      if(action==='consume')return {artifact_id:'old',version:'1',name:'note.txt',sha256:'a'.repeat(64),content:'first edition'}
      if(action==='submit') {
        assert.equal(payload.identity.agent_id,id);assert.equal(payload.attempt_id,'a')
        assert.equal(payload.lease_id,'l');assert.equal(payload.fencing_token,'f')
        return {status:payload.status}
      }
      if(action==='dispatch-file-check') {
        assert.equal(payload.identity.agent_id,id);assert.equal(payload.dispatch_id,'reservation');assert.equal(payload.lease_id,'l')
        assert.equal(payload.native_workspace,workspace)
        if(payload.path==='src/.env')throw Error('Kernel rejected protected descendant')
        assert.equal(payload.path,'src/output.txt');return {status:'ALLOWED'}
      }
      throw Error('unexpected action')
    })
    ctx.tools.register(defineTool({name:'ceo_agent_host',description:'fixture native tool',parameters:{action:{type:'string',required:true},payload:{type:'string',required:true}},
      output:{schema:{type:'object',additionalProperties:true},render:(_args,value)=>[{type:'text',text:JSON.stringify(value)}]},
      execute:(args,exec)=>auto.owns(exec.agent)?auto.child(exec.agent,args.action,JSON.parse(args.payload),exec):auto.next(exec.agent,JSON.parse(args.payload),exec)}))
    for (const name of ['read','write','edit'])ctx.tools.register(defineTool({
      name,description:'inert native file-call fixture',parameters:{file_path:{type:'string',required:true}},
      output:{schema:{type:'object',additionalProperties:true},render:()=>[{type:'text',text:'fixture'}]},
      execute:async()=>{nativeWrites++;return {ok:true}}}))
    const toolSet=async agent=>ctx.tools.resolve({agent,signal,model:{provider:'fixture',model:'fixture'}})
    const runTool=async(agent,name,args)=>{const set=await toolSet(agent);try{return (await ctx.tools.execute({agent,toolSet:set,signal,
      calls:[{type:'tool-call',id:'call-'+name,name,arguments:JSON.stringify(args)}]})).results[0].result}finally{set.dispose()}}
    const run=(agent,action,payload)=>runTool(agent,'ceo_agent_host',{action,payload:JSON.stringify(payload)})
    assert.equal((await run({...root},'dispatch-next',{project_id:'p'})).isError,true)
    assert.equal((await run(root,'dispatch-next',{project_id:'p',task_id:'forge'})).isError,true)
    assert.equal((await run(root,'dispatch-next',{project_id:'p'})).value.status,'STARTED')
    assert.equal(starts.length,1)
    assert.deepEqual(child.filter,{allow:['ceo_agent_host','read','write','edit']})
    assert.equal((await run(root,'dispatch-next',{project_id:'p'})).value.dispatch,false)
    assert.equal(starts.length,1)
    assert.equal((await run(root,'dispatch-next',{project_id:'p',retry_task_id:'t'})).isError,true)
    assert.equal((await run(root,'dispatch-next',{project_id:'p',retry_task_id:'t',retry_attempt_id:'old'})).value.dispatch,false)
    assert.equal(calls.at(-1).payload.retry_task_id,'t')
    assert.equal(calls.at(-1).payload.retry_attempt_id,'old')
    assert.equal(starts.length,1)
    const recovery={project_id:'p',recover_reviewer_dispatch_id:'old-dispatch',recover_reviewer_child_id:id,recover_reviewer_attempt_id:'a'}
    const beforeRecovery=calls.length
    assert.equal((await run(root,'dispatch-next',recovery)).isError,true)
    assert.equal((await run(root,'dispatch-next',{...recovery,recover_reviewer_child_id:undefined})).isError,true)
    assert.equal(calls.length,beforeRecovery)
    registryFault=true
    assert.equal((await run(root,'dispatch-next',{...recovery,recover_reviewer_child_id:'ceo-l1-missing'})).isError,true)
    assert.equal(calls.length,beforeRecovery)
    registryFault=false
    assert.equal((await run(root,'dispatch-next',{...recovery,recover_reviewer_child_id:'ceo-l1-missing'})).value.dispatch,false)
    assert.equal(calls.at(-1).payload.recover_reviewer_child_id,'ceo-l1-missing')
    assert.equal(calls.at(-1).payload.recover_reviewer_attempt_id,'a')
    const rework={task_id:'t',attempt_id:'a',review_id:'r',qa_attempt_id:'qa-a',qa_review_id:'qa-r'}
    const beforeRework=calls.length
    assert.equal((await run(root,'dispatch-next',{project_id:'p',rework:{...rework,path:'forged'}})).isError,true)
    assert.equal((await run(root,'dispatch-next',{project_id:'p',rework,retry_task_id:'t',retry_attempt_id:'a'})).isError,true)
    assert.equal((await run(child,'dispatch-next',{project_id:'p',rework})).isError,true)
    assert.equal(calls.length,beforeRework)
    assert.equal((await run(root,'dispatch-next',{project_id:'p',rework})).value.dispatch,false)
    assert.deepEqual(calls.at(-1).payload.rework,rework)
    assert.equal((await run(child,'review',{})).isError,true)
    assert.equal((await run(child,'declare',{identity:{agent_id:'root'}})).isError,true)
    await assert.rejects(auto.child(child,'declare',{identity:{agent_id:'root'}},{signal,callId:'bad-declare'}), /action=declare requires payload '\{\}'/)
    assert.match(starts[0].prompt[0].text,/each with the literal empty-object payload \{\}/)
    const workerGuide=starts[0].prompt[0].text.split('\nKernel assignment:')[0]
    assert.match(workerGuide,/SUBMITTED.*BLOCKED.*FAILED.*CANCELLED/)
    assert.match(workerGuide,/artifacts.*name.*content.*evidence.*artifact_index.*statement/)
    assert.match(workerGuide,/zero-based/)
    assert.match(workerGuide,/SUBMITTED requires.*nonempty.*at least one evidence entry per artifact/)
    assert.match(workerGuide,/plain filename/)
    assert.match(workerGuide,/omit cleanup_status.*UNAVAILABLE.*PENDING.*CLEANED.*evidence/i)
    assert.doesNotMatch(workerGuide,/PASSED/)
    assert.equal((await run(child,'declare',{})).isError,false)
    assert.equal((await runTool(child,'write',{file_path:'src/output.txt'})).isError,true)
    const read={artifact_id:'old'}
    assert.equal((await run(child,'consume',read)).isError,true)
    const claim=await run(child,'claim',{})
    assert.equal(claim.isError,false)
    assert.deepEqual(JSON.parse(claim.content[0].text),claim.value)
    assert.equal(claim.value.task_input.description,'fixture assignment')
    assert.deepEqual(claim.value.stop_conditions,['cancelled'])
    assert.equal(claim.value.upstream_artifacts[0].artifact_id,'old')
    assert.equal(Object.hasOwn(claim.value,'lease_id'),false)
    assert.equal(Object.hasOwn(claim.value,'fencing_token'),false)
    assert.equal(calls.at(-1).payload.identity.agent_id,id)
    assert.equal(calls.at(-1).payload.idempotency_key,'reservation')
    const beforeRead=calls.length
    for (const args of [{},[],{artifact_id:'other'},{...read,attempt_id:'forged'},{...read,lease_id:'l'},{...read,identity:{}},{...read,path:'src/output.txt'}]) {
      assert.equal((await run(child,'consume',args)).isError,true)
    }
    assert.equal((await run({...child},'consume',read)).isError,true)
    assert.equal(calls.length,beforeRead)
    const original=await run(child,'consume',read)
    assert.equal(original.isError,false)
    assert.equal(original.value.content,'first edition')
    assert.deepEqual(calls.at(-1),{action:'consume',payload:{artifact_id:'old',attempt_id:'a',lease_id:'l',
      fencing_token:'f',identity:{harness:'dsh',agent_id:id,provider_session_id:id}}})
    assert.match(workerGuide,/consume.*artifact_id.*supersedes/)
    assert.equal((await runTool(child,'write',{file_path:'src/.env'})).isError,true)
    assert.equal(nativeWrites,0)
    assert.equal((await runTool(child,'write',{file_path:'src/output.txt'})).isError,false)
    assert.equal(nativeWrites,1)
    const submission={status:'SUBMITTED',summary:'ready',artifacts:[{name:'note.txt',content:'fixture'}],
      evidence:[{artifact_index:0,statement:'produced test note'}]}
    const beforeSubmit=calls.length
    for (const key of ['lease_id','fencing_token']) {
      assert.equal((await run(child,'submit',{...submission,[key]:'forged'})).isError,true)
    }
    assert.equal(calls.length,beforeSubmit)
    assert.equal((await run(child,'submit',submission)).value.status,'SUBMITTED')

    // Existing native object after plugin reload has the reserved ID but no live reservation map.
    const orphan={...child,id:'ceo-l1-orphan',session:ctx.sessions.create('ceo-l1-orphan')}
    agents.set(orphan.id,orphan)
    const before=calls.length
    assert.equal((await run(orphan,'declare',{})).isError,true)
    assert.equal((await runTool(orphan,'write',{file_path:'src/output.txt'})).isError,true)
    assert.equal(nativeWrites,1)
    await assert.rejects(auto.child(orphan,'declare',{}, {signal,callId:'orphan'}), /not the assigned live native role/)
    await assert.rejects(ctx.serial('agent/created',{agent:orphan}), /unbound native child/)
    await assert.rejects(ctx.waterfall('agent/pre-step',{agent:orphan},async()=>({kind:'enter'})), /unbound native child/)
    assert.equal(calls.length,before)

    reviewReady=true
    assert.equal((await run(root,'dispatch-next',{project_id:'p'})).value.status,'STARTED')
    assert.equal((await run(reviewer,'consume',read)).isError,true)
    const reviewerGuide=starts.at(-1).prompt[0].text.split('\nKernel assignment:')[0]
    assert.match(reviewerGuide,/PASSED.*UNVERIFIED.*CHANGES_REQUESTED/)
    assert.match(reviewerGuide,/findings.*objects.*severity.*reason.*unverified.*strings/)
    assert.doesNotMatch(reviewerGuide,/SUBMITTED/)
    assert.match(starts.at(-1).prompt[0].text,/current frozen task, charter and acceptance requirements.*unverified lists material current requirements.*independently produced machine receipt.*scope, source, identifiers, counts and hashes match.*never claim you personally ran.*own-run requirement.*not material to current acceptance.*Do not downgrade material defects/)

  }finally{await ctx.fiber.dispose();rmSync(workspace,{recursive:true,force:true})}
})
