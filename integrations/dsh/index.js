import { studyBridge } from './model.js?guide=3'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { request } from 'node:http'
import { isAbsolute, join } from 'node:path'
import { homedir } from 'node:os'

export const name = 'readpetal'
export const inject = ['webServer']
const mount = '/readpetal'

export function handlerFor(socketPath, bridge) {
  if (!socketPath || !isAbsolute(socketPath)) throw new Error('请通过 tools/dsh_local.py 启动 KnowFlip')
  return (req, res) => {
    const url = new URL(req.url, 'http://localhost')
    if (url.pathname === mount) {
      res.writeHead(308, { location: mount + '/' + url.search }).end()
      return
    }
    if (!url.pathname.startsWith(mount + '/')) {
      res.writeHead(404).end()
      return
    }
    const key = req.headers['x-paperflow-ai']
    if (bridge && typeof key === 'string' && /^[a-f0-9]{32}$/.test(key)) {
      if (req.method === 'DELETE' && url.pathname === mount + '/api/model') {
        bridge.forget(key)
        res.writeHead(204).end()
        return
      }
      if (req.method === 'POST' && (url.pathname === mount + '/api/convert' || url.pathname === mount + '/api/duet')) bridge.allow(key)
    }
    // Preserve DSH's default route admission. Only forward document and model headers.
    const headers = { host: 'localhost' }
    for (const key of ['content-type', 'content-length', 'x-document', 'x-paperflow-ai']) {
      if (req.headers[key] !== undefined) headers[key] = req.headers[key]
    }
    const upstream = request({
      socketPath, path: url.pathname.slice(mount.length) + url.search,
      method: req.method, headers, agent: false,
    }, reply => {
      const { connection, 'transfer-encoding': transfer, ...endToEnd } = reply.headers
      // Only allow the host's own panel to frame the workbench, never reports.
      if (url.pathname === mount + '/' && endToEnd['content-security-policy']) {
        endToEnd['content-security-policy'] = endToEnd['content-security-policy'].replace("frame-ancestors 'none'", "frame-ancestors 'self'")
      }
      res.writeHead(reply.statusCode, endToEnd)
      reply.on('error', () => res.destroy())
      reply.pipe(res)
    })
    upstream.on('error', () => {
      if (res.headersSent || res.destroyed) return res.destroy()
      res.writeHead(502, { 'content-type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify({ error: 'KnowFlip 本地服务不可用，请重新启动专用实例。' }))
    })
    res.on('close', () => upstream.destroy())
    req.pipe(upstream)
  }
}

// Git installs are self-contained apart from the Python shipped by DSH.
// Keep the older pip and manually copied layouts working during upgrades.
function engine(python) {
  if (!python && import.meta.url.endsWith('/integrations/dsh/index.js')) {
    const resources = process.resourcesPath || '/Applications/DeepSeek Harness.app/Contents/Resources'
    return {
      python: join(resources, 'runtime/primary-runtime/dependencies/python/bin/python3'),
      args: ['-I', '-B', '-S', fileURLToPath(new URL('./bootstrap.py', import.meta.url)),
        join(homedir(), 'Library/Caches/PaperFlow/engine')],
      timeout: 250000,
    }
  }
  const path = import.meta.url.endsWith('/share/paperflow/dsh/index.js')
    ? '../../../bin/python' : '../venv/bin/python'
  return {
    python: python || fileURLToPath(new URL(path, import.meta.url)),
    args: ['-I', '-m', 'paperflow.desktop'], timeout: 15000,
  }
}

export function desktopService(python, getContext) {
  const command = engine(python)
  let child, ready, disposed = false
  function start() {
    if (disposed) return Promise.reject(new Error('KnowFlip closed'))
    if (ready) return ready
    const worker = spawn(command.python, command.args, {
      cwd: '/tmp', stdio: ['pipe', 'pipe', 'ignore'],
      env: { HOME: homedir(), PATH: '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', LANG: 'en_US.UTF-8' },
    })
    child = worker
    ready = new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        worker.kill()
        failed()
      }, command.timeout)
      let bridge
      function failed(code) {
        bridge?.dispose()
        bridge = undefined
        clearTimeout(timeout)
        if (child === worker) { child = undefined; ready = undefined }
        worker.stdin.end()
        reject(new Error(code === 11 ? 'dependencies' :
          code === 10 || code?.code === 'ENOENT' ? 'runtime' : 'startup'))
      }
      worker.once('error', failed)
      worker.once('close', failed)
      worker.stdin.on('error', failed)
      let line = ''
      worker.stdout.setEncoding('utf8').on('data', part => {
        line += part
        if (!line.includes('\n')) return
        clearTimeout(timeout)
        if (!/^\/tmp\/pf-[\w-]+\/web\.sock\n$/.test(line)) return failed()
        if (getContext) bridge = studyBridge(line.trim() + '.ai', getContext)
        resolve(handlerFor(line.trim(), bridge))
      })
    })
    return ready
  }
  return {
    async handler(req, res) {
      try {
        const forward = await start()
        if (res.destroyed) return
        if (disposed) throw new Error('KnowFlip closed')
        return forward(req, res)
      } catch (error) {
        if (res.destroyed || res.headersSent) return
        const reason = ['runtime', 'dependencies'].includes(error.message) ? error.message : 'startup'
        res.writeHead(503, { 'cache-control': 'no-store', 'content-type': 'text/html; charset=utf-8' })
        res.end('<!doctype html><body data-paperflow-error="' + reason + '"></body>')
      }
    },
    dispose() { disposed = true; child?.stdin.end() },
  }
}

export function apply(ctx) {
  let modelContext
  ctx.inject(['llm', 'agentDefaultModel'], scope => {
    scope.effect(() => {
      modelContext = scope
      return () => { if (modelContext === scope) modelContext = undefined }
    })
  })
  const getContext = () => modelContext
  ctx.effect(() => {
    const socket = process.env.PAPERFLOW_SOCKET
    const bridge = socket && studyBridge(socket + '.ai', getContext)
    const backend = socket
      ? { handler: handlerFor(socket, bridge), dispose: bridge.dispose }
      : desktopService(undefined, getContext)
    const unregister = ctx.webServer.register({ kind: 'prefix', path: mount, handler: backend.handler })
    return () => { unregister(); backend.dispose?.() }
  })
}
