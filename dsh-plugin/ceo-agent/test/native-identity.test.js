import test from 'node:test'
import assert from 'node:assert/strict'
import { apply } from '../index.js'

function host() {
  const registered = []
  apply({tools:{register:value=>registered.push(value)}}, {v2:true})
  return registered.find(value=>value.name==='ceo_agent_host')
}

test('DSH coordinator cannot proxy local Codex draft operations', async () => {
  const registered = []
  apply({tools: {register: agentTool => registered.push(agentTool)}}, {v2: true})
  const tool = registered.find(item => item.name === 'ceo_agent_coordinator')
  await assert.rejects(() => tool.execute({action: 'draft-start', payload: '{}'},
    {agent: {id: 'local-session'}, signal: AbortSignal.abort()}), /Codex only/)
})

test('DSH identity comes only from current native ToolRunContext Agent.id', async()=>{
  const agent={id:'native-session-123',get other(){throw Error('must not read other runtime data')}}
  const value=await host().execute({action:'identity',payload:'{}'},{agent,signal:new AbortController().signal})
  assert.equal(value.status,'OBSERVED')
  assert.deepEqual(value.identity,{harness:'dsh',provider_session_id:agent.id,agent_id:agent.id})
  assert.equal(value.source_ref,'ToolRunContext.agent.id')
})

test('standalone identity is unavailable and cannot use model supplied handle', async()=>{
  const value=await host().execute({action:'identity',payload:'{}'},{signal:new AbortController().signal})
  assert.equal(value.status,'UNAVAILABLE')
  assert.equal(value.identity,null)
  await assert.rejects(()=>host().execute({action:'identity',payload:'{"agent_id":"lead"}'},
    {agent:{id:'native-session'},signal:new AbortController().signal}),/identity takes no arguments/)
})

test('DSH cannot relay another agent identity on a host write', async()=>{
  await assert.rejects(()=>host().execute({action:'review',payload:JSON.stringify({identity:{harness:'dsh',provider_session_id:'other',agent_id:'other'}})},
    {agent:{id:'native-reviewer'},signal:new AbortController().signal}),/current native Agent/)
})
