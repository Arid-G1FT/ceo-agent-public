// Dedicated, optional stdio entry for personal agents. No access to the owner's MCP server.
import { pathToFileURL } from 'node:url'
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { z } from 'zod'

const text = z.string().min(1)
const epoch = z.number().int().positive()
const actions = {
  snapshot: ['Read approved preferences, project status, blockers, decisions and reminders.', {}],
  artifact: ['Read the exact reviewed version listed in the handoff.', { artifact_id: text }],
  intent: ['Propose a project instruction for the owner. Reuse the request ID on retry.',
    { epoch, request_id: text.max(128), instruction: text.max(4000) }],
  cursor: ['Record the last processed project event.', { epoch, cursor: z.number().int().nonnegative() }],
  take: ['Reserve one due reminder. Never send without a payload. UNKNOWN requires reconciliation.',
    { epoch, schedule_id: text }],
  ack: ['Acknowledge one delivery using the receiver receipt.', { epoch, delivery_id: text, receipt: text.max(200) }],
}

export function createRelayServer({ base, entry, project, credential, fetcher = fetch }) {
  const url = new URL(base)
  if (!(url.protocol === 'https:' || (url.protocol === 'http:' && url.hostname === '127.0.0.1')) ||
      url.username || url.password || url.search || url.hash || url.pathname !== '/' ||
      !['self', 'dot', 'muse'].includes(entry) || !z.uuid().safeParse(project).success ||
      typeof credential !== 'string' || !/^\S{32,512}$/.test(credential)) {
    throw new Error('invalid secretary binding')
  }
  const server = new McpServer({ name: 'ceo-secretary-' + entry, version: '1.0.0' })
  const endpoint = url.origin + '/v1/projects/' + project + '/call'
  for (const [action, [description, schema]] of Object.entries(actions)) {
    server.registerTool(action, { description, inputSchema: z.strictObject(schema) }, async (args, { signal }) => {
      try {
        const response = await fetcher(endpoint, {
          method: 'POST', redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
          headers: { Authorization: 'Bearer ' + credential, 'Content-Type': 'application/json' },
          body: JSON.stringify({ ...args, action }),
        })
        if (response.ok) {
          const result = JSON.stringify(await response.json())
          if (!result.includes(credential)) return { content: [{ type: 'text', text: result }] }
        }
        return { isError: true, content: [{ type: 'text', text: 'Relay denied or unavailable (' + response.status + ')' }] }
      } catch {
        return { isError: true, content: [{ type: 'text', text: 'No reliable receipt. Reconcile before retrying delivery.' }] }
      }
    })
  }
  return server
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const server = createRelayServer({ base: process.env.CEO_RELAY_ORIGIN, project: process.env.CEO_RELAY_PROJECT,
    entry: process.env.CEO_RELAY_ENTRY, credential: process.env.CEO_RELAY_CREDENTIAL })
  await server.connect(new StdioServerTransport())
}
