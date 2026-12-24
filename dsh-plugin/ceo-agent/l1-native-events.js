// Optional DSH host-local diagnostics. Never an admissible Kernel receipt.
const NO_AUTHORITY = Object.freeze({ authority: 'NONE', kernel_pairing: 'NOT_ESTABLISHED',
  write_receipt: 'UNAVAILABLE', usable_for_claim_or_review: false })
const unavailable = () => ({ status: 'UNAVAILABLE', ...NO_AUTHORITY })
const uint = value => Number.isSafeInteger(value) && value >= 0
const label = value => typeof value === 'string' && value.length > 0 && value.length <= 256
const MAX_STEP_CALLS = 1024

// Only the native meter owns accounting. Project the fields its public turn
// fold consumes, never retain messages, raw streams, tool bodies or route names.
const MAX_USAGE_EVENTS = 4096
const usageTypes = new Set(['turn/start', 'turn/end', 'step/start', 'step/end',
  'llm/retry', 'llm/retry-started', 'assistant/attempt', 'assistant/message'])
const tokenFields = ['inputTokens', 'outputTokens', 'totalTokens',
  'cacheReadTokens', 'cacheWriteTokens', 'reasoningTokens']

function sample(value) {
  if (value === undefined || value === null) return value
  if (typeof value !== 'object' || Array.isArray(value)) return { inputTokens: null }
  return Object.fromEntries(tokenFields.filter(k => Object.hasOwn(value, k))
    .map(k => [k, typeof value[k] === 'number' ? value[k] : null]))
}

function projectUsageEvent(event) {
  const d = event.data
  const data = { turn: uint(d.turn) ? d.turn : null,
    ...(d.step === undefined ? {} : { step: uint(d.step) ? d.step : null }) }
  if (event.type === 'assistant/message' || event.type === 'assistant/attempt') {
    // The official fold reads the last raw usage chunk. Keep only that
    // native sample, not generated text/reasoning/tool blocks or caller data.
    const last = Array.isArray(d.stream)
      ? d.stream.findLast(r => r.type === 'chunk' && r.chunk?.type === 'usage') : undefined
    data.stream = last ? [{ type: 'chunk', chunk: { type: 'usage', usage: sample(last.chunk.usage) } }] : []
    if (event.type === 'assistant/message') {
      if (d.usage !== undefined) data.usage = sample(d.usage)
      // This diagnostic never attributes charges to a provider. The fold's
      // optional route projection is deliberately omitted without inventing names.
      data.message = { source: { provider: '', model: '' } }
    }
  }
  return { type: event.type, data }
}

function collectMeterEvent(turn, event) {
  if (!turn?.usageEvents || !usageTypes.has(event.type)) return
  if (turn.usageEvents.length >= MAX_USAGE_EVENTS) {
    turn.usageEvents = null
    return
  }
  turn.usageEvents.push(projectUsageEvent(event))
}

function nativeUsage(turn) {
  if (!turn.deriveUsage) return { status: 'UNAVAILABLE', reason: 'NATIVE_METER_UNAVAILABLE' }
  if (!turn.usageEvents) return { status: 'UNAVAILABLE', reason: 'NATIVE_USAGE_INCOMPLETE' }
  try {
    const result = turn.deriveUsage(turn.usageEvents)
    if (result && uint(result.totalTokens)) return { status: 'OBSERVED_LOCAL_UNATTESTED', total_tokens: result.totalTokens }
  } catch { /* Never replace a missing or failed official meter with estimates. */ }
  return { status: 'UNAVAILABLE', reason: 'NATIVE_USAGE_INCOMPLETE' }
}

export function createNativeObservation(lookupSession, getNativeMeter = () => undefined) {
  const live = new WeakMap()
  function owns(session) {
    try {
      return session && label(session.id) && session.header?.id === session.id && lookupSession(session.id) === session
    } catch { return false }
  }

  function created(session) {
    try {
      if (!owns(session) || !uint(session.seq) || live.has(session)) return
      live.set(session, { expected: session.seq, invalid: false, last: null, turn: null,
        lastTurn: null, route: false, cap: false })
    } catch { /* Diagnostics must never veto host session creation. */ }
  }

  function disposed(session) { live.delete(session) }

  function onEvent(session, event) {
    if (!owns(session)) return
    const s = live.get(session)
    if (!s || s.invalid) return
    const invalidate = () => { s.invalid = true; s.last = null; s.turn = null }
    try {
      // Every notification, including nonprojected events, advances the cursor.
      // A single append publishes its latest seq; a batch publishes its exact member.
      if (!uint(event?.seq) || event.seq !== s.expected || !uint(session.seq) ||
          event.seq >= session.seq || (session.currentBatchPublication === undefined
            ? session.seq !== event.seq + 1 : session.currentBatchPublication !== event)) return invalidate()
      s.expected++
      const d = event.data
      if (event.type === 'turn/start') {
        if (s.turn || !uint(d.turn) || (s.lastTurn !== null && d.turn <= s.lastTurn)) return invalidate()
        const deriveUsage = getNativeMeter()
        s.turn = { turn: d.turn, step: null, previousStep: null, calls: 0, results: 0,
          attemptEvents: 0, routeAndCap: true, deriveUsage: typeof deriveUsage === 'function' ? deriveUsage : null,
          usageEvents: typeof deriveUsage === 'function' ? [] : null }
        collectMeterEvent(s.turn, event)
        return
      }
      if (event.type === 'request/context') {
        s.route = label(d.provider) && label(d.model)
        return
      }
      if (event.type === 'request/header') {
        s.cap = uint(d.header?.config?.maxTokens) && d.header.config.maxTokens > 0
        return
      }

      const t = s.turn
      collectMeterEvent(t, event)
      if (event.type === 'step/start') {
        if (!t || d.turn !== t.turn || t.step || !uint(d.step) ||
            (t.previousStep !== null && d.step <= t.previousStep)) return invalidate()
        t.step = { id: d.step, pending: new Map(), seen: new Set() }
        return
      }
      if (event.type === 'turn/end') {
        if (!t || d.turn !== t.turn || t.step || !label(d.reason?.kind)) return invalidate()
        s.lastTurn = t.turn
        s.last = { terminal: d.reason.kind === 'completed' ? 'COMPLETED' : 'OTHER',
          // A pair can describe a skipped/failed tool, not proof of execution.
          matched_pairs: t.results, call_events: t.calls, attempt_events: t.attemptEvents,
          route_and_cap_metadata_seen: t.attemptEvents > 0 && t.routeAndCap,
          local_reported_usage: nativeUsage(t) }
        s.turn = null
        return
      }
      if (!['assistant/message', 'assistant/attempt', 'tool/call', 'tool/result', 'step/end'].includes(event.type)) return
      const step = t?.step
      if (!step || d.turn !== t.turn || d.step !== step.id) return invalidate()
      if (event.type === 'tool/call') {
        if (!label(d.callId) || !label(d.name) || step.seen.has(d.callId) ||
            step.seen.size >= MAX_STEP_CALLS) return invalidate()
        step.pending.set(d.callId, { seq: event.seq, diagnostic: d.name === 'ceo_agent_host' })
        step.seen.add(d.callId)
        t.calls++
      } else if (event.type === 'tool/result') {
        const id = d.message?.toolCallId
        const call = step.pending.get(id)
        if (!call || !Array.isArray(event.sourceEventSeqs) || event.sourceEventSeqs.length !== 1 ||
            event.sourceEventSeqs[0] !== call.seq) return invalidate()
        step.pending.delete(id)
        t.results++
      } else if (event.type === 'assistant/message' || event.type === 'assistant/attempt') {
        t.attemptEvents++
        t.routeAndCap = t.routeAndCap && s.route && s.cap
      } else {
        if (step.pending.size !== 0) return invalidate()
        t.previousStep = step.id
        t.step = null
      }
    } catch { invalidate() }
  }

  function diagnostic(args, exec) {
    // This status is deliberately previous local completed turn only. It
    // cannot substitute for a current attempt or owner approval, even if every
    // native observation is valid. This observation never reaches runHelper.
    if (!args || Object.keys(args).some(key => !['action', 'payload'].includes(key)) ||
        args.action !== 'l1-native-events' || (args.payload !== undefined && args.payload !== '{}')) {
      throw new Error('l1-native-events accepts no project, actor, grant, attempt, lease or payload')
    }
    try {
      const session = exec?.agent?.session
      if (!owns(session) || exec.agent.id !== session.id || exec.name !== 'ceo_agent_host' ||
          exec.arguments !== args || exec.signal?.aborted !== false || !label(exec.callId)) return unavailable()
      const s = live.get(session)
      if (!s || s.invalid || s.expected !== session.seq || !s.last ||
          !s.turn?.step?.pending.get(exec.callId)?.diagnostic) return unavailable()
      return { status: 'OBSERVED_LOCAL_ONLY', ...NO_AUTHORITY,
        scope: 'PREVIOUS_TERMINATED_TURN_SAME_LIVE_SESSION', ...s.last,
        local_reported_usage: { ...s.last.local_reported_usage } }
    } catch { return unavailable() }
  }
  return { created, disposed, onEvent, diagnostic }
}

export function attachNativeObservation(ctx, enabled) {
  let ledger, deriveUsage
  // Opt in using host configuration. Do not make sessions a required dependency
  // for unrelated existing V2 plugin tools or capture existing histories.
  if (enabled === true && typeof ctx.inject === 'function') {
    // Optional public host export. An older/incompatible plugin installation
    // must remain usable, but never makes up a token total.
    void import('@deepseek-ai/dsh-token-meter/client').then(meter => {
      if (typeof meter.deriveTurnTokenUsage === 'function') deriveUsage = meter.deriveTurnTokenUsage
    }).catch(() => {})
    ctx.inject(['sessions'], scope => {
      const current = createNativeObservation(id => scope.sessions.get(id), () => deriveUsage)
      ledger = current
      scope.on('session/created', current.created)
      scope.on('session/disposed', current.disposed)
      scope.on('session/event', current.onEvent)
      scope.effect(() => () => { if (ledger === current) ledger = undefined })
    })
  }
  return (args, exec) => {
    // Check selectors on disabled/unsupported host too; never forward payload or
    // return a lease. A local status object is intentionally not a grant.
    if (ledger) return ledger.diagnostic(args, exec)
    return createNativeObservation(() => undefined).diagnostic(args, exec)
  }
}
