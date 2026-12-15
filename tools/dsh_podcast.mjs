// Developer-only loopback mount in a minimal DSH profile. Reuse the product's
// per-document grants and the host's provider; no generic completion endpoint.
import { createServer } from 'node:http'
import { pathToFileURL } from 'node:url'

const base = pathToFileURL(process.env.PAPERFLOW_INTEGRATION + '/')
const { handlerFor } = await import(new URL('index.js', base))
const { studyBridge } = await import(new URL('model.js', base))
export const name = 'paperflow-podcast'
export const inject = ['llm', 'agentDefaultModel']

export function apply(ctx) {
  ctx.effect(() => {
    const socket = process.env.PAPERFLOW_SOCKET
    const port = Number(process.env.PAPERFLOW_PORT)
    const host = '127.0.0.1:' + port
    const bridge = studyBridge(socket + '.ai', () => ctx)
    const forward = handlerFor(socket, bridge)
    const server = createServer((req, res) => {
      if (req.headers.host !== host ||
          (req.headers.origin && req.headers.origin !== 'http://' + host) ||
          (req.headers['sec-fetch-site'] && !['same-origin','none'].includes(req.headers['sec-fetch-site'])) ||
          (req.method === 'POST' && req.headers.origin !== 'http://' + host)) {
        res.writeHead(403).end()
        return
      }
      forward(req, res)
    })
    server.on('error', () => { console.error('本机端口不可用'); process.exitCode = 1; server.close() })
    server.listen(port, '127.0.0.1', () => {
      const {provider, model} = ctx.agentDefaultModel.currentSelection()
      console.log('KnowFlip', provider, model, 'http://' + host + '/readpetal/')
    })
    return () => { server.close(); server.closeAllConnections(); bridge.dispose() }
  })
}
