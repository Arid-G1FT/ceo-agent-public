// DSH loads browser plugins as lazy CommonJS factories.
window.__ModuleLoader__.load({ id: 'dsh-ceo-agent', factory(require) {
  const { createElement: element } = require('react')
  const slot = 'tool.call.toolview'
  const titles = {
    ceo_agent_host: '审批请求',
    ceo_agent_decisions: '待决策',
    ceo_agent_artifacts: '交付产物',
  }
  const palette = {
    idle: ['#334155', '#e2e8f0'],
    error: ['#991b1b', '#fee2e2'],
    pending: ['#854d0e', '#fef3c7'],
    ready: ['#1e40af', '#dbeafe'],
  }

  function readObject(raw) {
    try {
      const value = JSON.parse(raw)
      if (value && typeof value === 'object' && !Array.isArray(value)) return value
    } catch {}
    return {}
  }

  function loopbackUrl(raw) {
    if (typeof raw !== 'string') return
    try {
      const url = new URL(raw)
      if (url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
          && !url.username && !url.password && !url.hash) return url
    } catch {}
  }

  function reportLink(raw, projectId) {
    const url = loopbackUrl(raw)
    if (url && projectId && !url.search
        && url.pathname === `/api/v2/host/projects/${encodeURIComponent(projectId)}/kickoff-report`) return url.href
  }

  function detailLink(meta, projectId, decision) {
    if (!projectId || meta.project_id !== projectId || meta.authority !== 'LOCAL_KERNEL') return
    const base = loopbackUrl(meta.location)
    const url = loopbackUrl(meta.detail_url)
    if (!base || base.search || !url || url.origin !== base.origin) return
    const root = base.pathname.replace(/\/$/, '')
    if (decision && url.pathname === `${root}/api/v1/decisions`
        && url.searchParams.size === 1 && url.searchParams.get('project_id') === projectId) return url.href
    if (!decision && !url.search && url.pathname === `${root}/api/v1/projects/${encodeURIComponent(projectId)}/artifacts`) return url.href
  }

  function genericTool({ toolName, block, phase }, raw) {
    const lines = block.content?.filter(item => item.type === 'text').map(item => item.text) ?? []
    const details = [raw, ...lines].filter(Boolean).join('\n\n')
    const status = phase !== 'result' ? ' · 执行中' : block.isError ? ' · 执行失败' : ''
    return element('details', null, element('summary', null, toolName + status),
      details && element('pre', { style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } }, details))
  }

  function renderCard(props) {
    const { toolName, phase, block } = props
    const raw = phase === 'result' ? block.call?.argsRaw : block.argsRaw
    const args = readObject(raw)
    const approval = toolName === 'ceo_agent_host'
    const decision = toolName === 'ceo_agent_decisions'
    if (approval && (args.action ?? block.args?.text('action')) !== 'kickoff-report') return genericTool(props, raw)
    const project = approval ? readObject(args.payload).project_id : args.project_id
    const projectId = typeof project === 'string' && project.length <= 128 ? project : undefined

    let tone = 'idle'
    let label = '读取中'
    let description
    let href
    if (phase === 'result') {
      const meta = block.meta ?? {}
      const { authority, project_id, count, pending, url } = meta
      if (block.isError) {
        tone = 'error'
        label = '读取失败'
      } else if ((authority !== undefined && authority !== 'LOCAL_KERNEL') || (project_id !== undefined && project_id !== projectId)) {
        label = '详情不可用'
      } else if (approval) {
        href = reportLink(url, projectId)
        tone = href ? 'ready' : 'idle'
        label = href ? '报告已就绪' : '详情不可用'
      } else if (Number.isSafeInteger(count) && count >= 0 && (!decision
        || (Number.isSafeInteger(pending) && pending >= 0 && pending <= count))) {
        tone = decision && pending ? 'pending' : 'ready'
        label = decision && pending ? '待处理' : '已读取'
        description = decision ? `待处理 ${pending} 项，共 ${count} 项。` : `已登记 ${count} 项。`
        href = detailLink(meta, projectId, decision)
      } else {
        label = '详情不可用'
      }
    }
    const [color, background] = palette[tone]
    const hrefLabel = approval ? '打开审批报告' : decision ? '查看待决策详情' : '查看交付详情'
    return element('div', { 'data-ceo-agent-card': toolName, style: { display: 'grid', gap: 6, padding: '6px 0' } },
      element('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
        element('strong', null, titles[toolName]),
        element('span', { style: { color, background, borderRadius: 6, fontSize: '0.85em', padding: '1px 6px' } }, label)),
      description && element('span', null, description),
      element('span', { style: { overflowWrap: 'anywhere' } }, '本机 Kernel',
        projectId ? ` · 项目 ${projectId}` : decision ? ' · 全部本机项目' : ''),
      href && element('a', { href, target: '_blank', rel: 'noopener noreferrer' }, hrefLabel))
  }

  return {
    name: 'ceo-agent-client-view',
    inject: ['slots'],
    apply(ctx) {
      ctx.slots.inject(slot, function* () {
        for (const key of Object.keys(titles)) yield ctx.slots.register({ name: slot, key }, renderCard)
      })
    },
  }
} })
