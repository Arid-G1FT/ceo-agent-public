import test from 'node:test'
import assert from 'node:assert/strict'
import { createNativeObservation, attachNativeObservation } from '../l1-native-events.js'

const nativeMeter = await import('@deepseek-ai/dsh-token-meter/client').then(m => m.deriveTurnTokenUsage).catch(() => undefined)
const unknownUsage = meter => ({ status: 'UNAVAILABLE', reason: meter ? 'NATIVE_USAGE_INCOMPLETE' : 'NATIVE_METER_UNAVAILABLE' })

const source = (meter = nativeMeter) => {
  const sessions = new Map(), observer = createNativeObservation(id => sessions.get(id), () => meter)
  function create(id, start = 0) {
    const session = { id, header: { id }, seq: start }
    sessions.set(id, session)
    observer.created(session)
    return session
  }
  function emit(session, type, data, extra = {}) {
    const event = { type, data, seq: session.seq++, ...extra }
    observer.onEvent(session, event)
    return event.seq
  }
  function begin(session, turn, step) {
    emit(session, 'turn/start', { turn })
    emit(session, 'opaque-event', {})
    emit(session, 'step/start', { turn, step })
  }
  function finishTurn(session, turn, step) {
    emit(session, 'step/end', { turn, step })
    emit(session, 'turn/end', { turn, reason: { kind: 'completed' } })
  }
  function complete(session, usage = { inputTokens: 7, outputTokens: 3, totalTokens: 10 }) {
    begin(session, 1, 1)
    emit(session, 'request/header', { header: { config: { maxTokens: 128 } } })
    emit(session, 'request/context', { provider: 'fixture', model: 'fixture' })
    emit(session, 'assistant/message', { turn: 1, step: 1, usage, stream: [] })
    const seq = emit(session, 'tool/call', { turn: 1, step: 1, callId: 'same-id', name: 'mark', arguments: 'private' })
    emit(session, 'tool/result', { turn: 1, step: 1, message: { toolCallId: 'same-id', content: ['private'] } }, { sourceEventSeqs: [seq] })
    finishTurn(session, 1, 1)
  }
  function current(session, turn = 2) {
    begin(session, turn, 1)
    emit(session, 'tool/call', { turn, step: 1, callId: 'diagnose', name: 'ceo_agent_host' })
    const args = { action: 'l1-native-events', payload: '{}' }
    const exec = { agent: { id: session.id, session }, name: 'ceo_agent_host',
      arguments: args, signal: new AbortController().signal, callId: 'diagnose' }
    return { args, exec, summary: () => observer.diagnostic(args, exec) }
  }
  return { observer, sessions, create, emit, begin, complete, finishTurn, current }
}
function noReceipt(result) {
  assert.equal(result.authority, 'NONE')
  assert.equal(result.kernel_pairing, 'NOT_ESTABLISHED')
  assert.equal(result.write_receipt, 'UNAVAILABLE')
  assert.equal(result.usable_for_claim_or_review, false)
}
test('same call ID on distinct native sessions stays distinct; usage not transferable', () => {
  const x = source(), a = x.create('A'), b = x.create('B')
  x.complete(a)
  x.complete(b, { inputTokens: 9, outputTokens: 4, totalTokens: 13 })
  const aa = x.current(a).summary(), bb = x.current(b).summary()
  for (const r of [aa, bb]) {
    noReceipt(r)
    assert.equal(r.status, 'OBSERVED_LOCAL_ONLY')
    assert.equal(r.matched_pairs, 1)
    assert.equal(r.terminal, 'COMPLETED')
    assert.equal(r.route_and_cap_metadata_seen, true)
    assert.doesNotMatch(JSON.stringify(r), /same-id|fixture|private|diagnose/)
  }
  assert.deepEqual(aa.local_reported_usage, nativeMeter ? { status: 'OBSERVED_LOCAL_UNATTESTED', total_tokens: 10 } : unknownUsage(nativeMeter))
  assert.deepEqual(bb.local_reported_usage, nativeMeter ? { status: 'OBSERVED_LOCAL_UNATTESTED', total_tokens: 13 } : unknownUsage(nativeMeter))
})
test('missing attempt or total stays unknown despite a matching tool call', () => {
  for (const usage of [null, { inputTokens: 7, outputTokens: 3 }, { inputTokens: 7, outputTokens: 3, totalTokens: 8 }]) {
    const x = source(), a = x.create('A')
    x.complete(a, usage)
    const r = x.current(a).summary()
    noReceipt(r)
    assert.equal(r.status, 'OBSERVED_LOCAL_ONLY')
    assert.deepEqual(r.local_reported_usage, unknownUsage(nativeMeter))
  }
})
test('retry attempt stream is counted once; a missing attempt makes overall usage unavailable', () => {
  for (const unknown of [false, true]) {
    const x = source(), a = x.create('A')
    x.begin(a, 1, 1)
    x.emit(a, 'assistant/attempt', { turn: 1, step: 1,
      stream: unknown ? [] : [{ type: 'chunk', chunk: { type: 'usage', usage: { inputTokens: 1, outputTokens: 2, totalTokens: 3 } } }] })
    x.emit(a, 'llm/retry', { turn: 1, step: 1 })
    x.emit(a, 'llm/retry-started', { turn: 1, step: 1 })
    x.emit(a, 'assistant/message', { turn: 1, step: 1, usage: { inputTokens: 7, outputTokens: 3, totalTokens: 10 }, stream: [] })
    x.finishTurn(a, 1, 1)
    const r = x.current(a).summary()
    assert.equal(r.attempt_events, 2)
    noReceipt(r)
    assert.deepEqual(r.local_reported_usage, unknown || !nativeMeter ? unknownUsage(nativeMeter)
      : { status: 'OBSERVED_LOCAL_UNATTESTED', total_tokens: 13 })
  }
})
test('wrong native object, unresolved calls and forged result source seq are never accepted', () => {
  const x = source(), a = x.create('A')
  x.complete(a)
  const current = x.current(a)
  const impostor = { ...a, header: { id: 'A' } }
  noReceipt(x.observer.diagnostic(current.args, { ...current.exec, agent: { id: 'A', session: impostor } }))
  assert.equal(x.observer.diagnostic(current.args, { ...current.exec, agent: { id: 'A', session: impostor } }).status, 'UNAVAILABLE')
  assert.equal(current.summary().status, 'OBSERVED_LOCAL_ONLY')
  const y = source(), b = y.create('B')
  y.begin(b, 1, 1)
  const seq = y.emit(b, 'tool/call', { turn: 1, step: 1, callId: 'same-id', name: 'mark' })
  y.emit(b, 'tool/result', { turn: 1, step: 1, message: { toolCallId: 'same-id' } }, { sourceEventSeqs: [seq - 1] })
  y.finishTurn(b, 1, 1)
  assert.equal(y.current(b).summary().status, 'UNAVAILABLE')
})
test('sequence gap, repeated notification and stale disposed generation do not reuse summaries', () => {
  for (const gap of [true, false]) {
    const x = source(), a = x.create('A')
    x.complete(a)
    const current = x.current(a)
    if (gap) {
      a.seq++
      x.emit(a, 'opaque-event', {})
    } else {
      x.observer.onEvent(a, { type: 'opaque-event', data: {}, seq: a.seq - 1 })
    }
    assert.equal(current.summary().status, 'UNAVAILABLE')
  }
  const x = source(), a = x.create('A')
  x.complete(a)
  const current = x.current(a)
  x.observer.disposed(a)
  x.sessions.delete('A')
  const replacement = x.create('A', a.seq)
  assert.equal(current.summary().status, 'UNAVAILABLE')
  assert.equal(x.current(replacement, 3).summary().status, 'UNAVAILABLE')
})
test('scope, actor, grant, attempt, stale lease and fence arguments rejected even disabled', () => {
  const x = source(), a = x.create('A')
  x.complete(a)
  const { args, exec } = x.current(a)
  const off = attachNativeObservation({}, false)
  for (const selector of ['project_id', 'actor', 'grant', 'attempt_id', 'lease_id', 'fencing_token']) {
    for (const query of [{ ...args, [selector]: 'stale' }, { ...args, payload: JSON.stringify({[selector]:'stale'}) }]) {
      assert.throws(() => x.observer.diagnostic(query, exec), /accepts no/)
      assert.throws(() => off(query, exec), /accepts no/)
    }
  }
  noReceipt(off(args, exec))
  assert.equal(off(args, exec).status, 'UNAVAILABLE')
  assert.equal(x.observer.diagnostic(args, { ...exec, arguments: { ...args } }).status, 'UNAVAILABLE')
  assert.equal(x.observer.diagnostic(args, { ...exec, callId: 'not-current' }).status, 'UNAVAILABLE')
})
test('no missing step usage or report on half-closed or unmatched turn', () => {
  const x = source(), a = x.create('A')
  x.begin(a, 1, 1)
  x.emit(a, 'assistant/message', { turn: 1, step: 1, usage: { inputTokens: 1, outputTokens: 1, totalTokens: 2 }, stream: [] })
  x.emit(a, 'step/end', { turn: 1, step: 1 })
  x.emit(a, 'step/start', { turn: 1, step: 2 })
  x.finishTurn(a, 1, 2)
  assert.deepEqual(x.current(a).summary().local_reported_usage, unknownUsage(nativeMeter))
  const y = source(), b = y.create('B')
  y.begin(b, 1, 1)
  y.emit(b, 'tool/call', { turn: 1, step: 1, callId: 'missing', name: 'mark' })
  y.finishTurn(b, 1, 1)
  assert.equal(y.current(b).summary().status, 'UNAVAILABLE')
})

test('missing native meter never derives a total even if every sample looks complete', () => {
  const x = source(null), a = x.create('A')
  x.complete(a)
  const r = x.current(a).summary()
  noReceipt(r)
  assert.equal(r.status, 'OBSERVED_LOCAL_ONLY')
  assert.deepEqual(r.local_reported_usage, unknownUsage(null))
})

test('official native lifecycle and usage validation: four contradictory cases and normal controls',
  { skip: nativeMeter ? false : 'Host native deriveTurnTokenUsage export unavailable; fallback separately covered' }, () => {
  const U = { inputTokens: 7, outputTokens: 3, totalTokens: 10 }
  const cases = { legit: 10, 'legit-retry': 20, 'legit-partial-cache': 20, 'retry-unsettled': null,
    'invalid-reasoning': null, 'inconsistent-full-cache': null, 'duplicate-message': null, 'skipped-tool-pair': 10 }
  for (const [kind, expected] of Object.entries(cases)) {
    const x = source(), a = x.create('A'), original = []
    // Explicit native oracle is the same public host fold applied to the
    // full original fixture events, not the candidate's projection.
    const add = (type, data, extra = {}) => {
      const seq = x.emit(a, type, data, extra)
      original.push({ type, data, seq, ...extra })
      return seq
    }
    const message = { source: { provider: 'fixture-private-provider', model: 'fixture-private-model' }, content: ['private'] }
    const msg = usage => add('assistant/message', { turn: 1, step: 1, message, usage, stream: [] })
    add('turn/start', { turn: 1 }); add('step/start', { turn: 1, step: 1 })
    add('request/context', { provider: 'fixture-private-provider', model: 'fixture-private-model' })
    add('request/header', { header: { config: { maxTokens: 128 } } })
    if (kind === 'retry-unsettled' || kind === 'legit-retry') {
      add('assistant/attempt', { turn: 1, step: 1, stream: [{ type: 'chunk', chunk: { type: 'usage', usage: U } }] })
      add('llm/retry', { turn: 1, step: 1, retryId: 'retry-1' })
      add('llm/retry-started', { turn: 1, step: 1, retryId: 'retry-1' })
      if (kind === 'legit-retry') msg(U)
    } else if (kind === 'invalid-reasoning') msg({ ...U, reasoningTokens: 17 })
    else if (kind === 'inconsistent-full-cache') msg({ ...U, cacheReadTokens: 1, cacheWriteTokens: 1, totalTokens: 999 })
    else if (kind === 'legit-partial-cache') msg({ ...U, totalTokens: 20 })
    else if (kind === 'duplicate-message') { msg(U); msg(U) }
    else if (kind === 'skipped-tool-pair') {
      msg(U)
      const seq = add('tool/call', { turn: 1, step: 1, callId: 'skipped', name: 'marker', arguments: '{}' })
      add('tool/result', { turn: 1, step: 1, message: { toolCallId: 'skipped', content: [], isError: true },
        error: { code: 'TOOL_ABORTED_BEFORE_DISPATCH' } }, { sourceEventSeqs: [seq] })
    } else msg(U)
    add('step/end', { turn: 1, step: 1 })
    add('turn/end', { turn: 1, reason: { kind: kind === 'retry-unsettled' ? 'error' : 'completed' } })
    assert.equal(nativeMeter(original)?.totalTokens ?? null, expected, kind)
    const r = x.current(a).summary()
    noReceipt(r)
    assert.equal(r.status, 'OBSERVED_LOCAL_ONLY', kind)
    assert.deepEqual(r.local_reported_usage, expected === null ? unknownUsage(nativeMeter)
      : { status: 'OBSERVED_LOCAL_UNATTESTED', total_tokens: expected }, kind)
    assert.doesNotMatch(JSON.stringify(r), /private|executed_calls|matched_calls/)
    if (kind === 'skipped-tool-pair') assert.equal(r.matched_pairs, 1)
  }
})

test('meter projection contains only required lifecycle and sample fields, no bodies or names', () => {
  let projected
  const x = source(events => { projected = events; return undefined })
  const a = x.create('A')
  x.complete(a)
  const r = x.current(a).summary()
  noReceipt(r)
  assert.deepEqual(r.local_reported_usage, unknownUsage(true))
  assert.ok(Array.isArray(projected))
  assert.doesNotMatch(JSON.stringify(projected), /private|fixture|same-id|arguments|content/)
  assert.deepEqual(projected.map(event => event.type),
    ['turn/start','step/start','assistant/message','step/end','turn/end'])
})
