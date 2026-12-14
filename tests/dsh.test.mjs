import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { mkdtemp, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { desktopService, handlerFor } from '../integrations/dsh/index.js'

test('the DSH plugin needs an instance-specific socket', () => {
  assert.throws(() => handlerFor(''))
  assert.throws(() => handlerFor('shared.sock'))
})

test('mount forwards local document data, not host headers, and fails closed on shutdown', async t => {
  const dir = await mkdtemp('/tmp/pf-test-')
  const socket = join(dir, 'app.sock')
  let received
  const backend = createServer(async (req, res) => {
    const chunks = []
    for await (const chunk of req) chunks.push(chunk)
    received = { headers: req.headers, url: req.url, body: Buffer.concat(chunks) }
    res.writeHead(422, { 'content-type': 'application/json', 'cache-control': 'no-store' })
    res.end('{"error":"invalid document"}')
  })
  const proxy = createServer(handlerFor(socket))
  t.after(async () => {
    proxy.close()
    if (backend.listening) backend.close()
    await rm(dir, { recursive: true, force: true })
  })
  await once(backend.listen(socket), 'listening')
  await once(proxy.listen(0, '127.0.0.1'), 'listening')
  const origin = 'http://127.0.0.1:' + proxy.address().port
  const moved = await fetch(origin + '/readpetal', { redirect: 'manual' })
  assert.equal(moved.status, 308)
  assert.equal(moved.headers.get('location'), '/readpetal/')
  assert.equal((await fetch(origin + '/api/convert')).status, 404)
  const payload = Buffer.from([0, 255, 1, 2, 3])
  const result = await fetch(origin + '/readpetal/api/convert?originals=1', {
    method: 'POST',
    headers: { 'content-type': 'application/pdf', 'x-document': 'test', 'x-host-only': 'private' },
    body: payload,
  })
  assert.equal(result.status, 422)
  assert.equal(result.headers.get('cache-control'), 'no-store')
  assert.deepEqual(await result.json(), { error: 'invalid document' })
  assert.equal(received.url, '/api/convert?originals=1')
  assert.equal(received.headers['x-document'], 'test')
  assert.equal(received.headers['x-host-only'], undefined)
  assert.deepEqual(received.body, payload)
  await new Promise(resolve => backend.close(resolve))
  assert.equal((await fetch(origin + '/readpetal/')).status, 502)
})

test('desktop backend shares startup and restricts embedding to its host', async t => {
  const { execFileSync } = await import('node:child_process')
  const python = execFileSync('python', ['-c', 'import sys;print(sys.executable)']).toString().trim()
  const backend = desktopService(python)
  const proxy = createServer(backend.handler)
  t.after(() => { proxy.close(); backend.dispose() })
  await once(proxy.listen(0, '127.0.0.1'), 'listening')
  const url = 'http://127.0.0.1:' + proxy.address().port + '/readpetal/'
  const [home, asset] = await Promise.all([fetch(url), fetch(url + 'static/app.js')])
  assert.equal(home.status, 200)
  assert.equal(asset.status, 200)
  assert.match(home.headers.get('content-security-policy'), /frame-ancestors 'self'/)
  assert.match(asset.headers.get('content-security-policy'), /frame-ancestors 'none'/)
  const html = await home.text()
  assert.match(html, /本机处理/)
  assert.match(html, /使用 DSH 默认模型/)
  assert.match(html, /提供方可能在云端/)
  assert.doesNotMatch(html, /不调用大语言模型|精简版 PDF/)
  assert.doesNotMatch(html, /上传到当前 ReadPetal 服务|如果你连接的是另一台设备/)
  await asset.text()
  backend.dispose()
  assert.equal((await fetch(url)).status, 503)
})

test('an unavailable desktop engine fails only this mount and can be retried', async t => {
  const backend = desktopService('/does/not/exist/python')
  const proxy = createServer(backend.handler)
  t.after(() => { proxy.close(); backend.dispose() })
  await once(proxy.listen(0, '127.0.0.1'), 'listening')
  const url = 'http://127.0.0.1:' + proxy.address().port + '/readpetal/'
  for (let n = 0; n < 2; n++) {
    const failure = await fetch(url)
    assert.equal(failure.status, 503)
    assert.match(await failure.text(), /data-paperflow-error="runtime"/)
  }
})

test('the bundled desktop plugin starts its own Python outside the checkout', async t => {
  const { execFileSync } = await import('node:child_process')
  const { copyFile, mkdir, writeFile } = await import('node:fs/promises')
  const { pathToFileURL } = await import('node:url')
  const prefix = await mkdtemp('/tmp/pf desktop-')
  t.after(() => rm(prefix, { recursive: true, force: true }))
  // Preserve the interpreter's real venv prefix when starting it from our test layout.
  const python = execFileSync('python', ['-c', 'import shlex,sys; print(shlex.quote(sys.executable))']).toString().trim()
  await mkdir(join(prefix, 'bin'))
  await writeFile(join(prefix, 'bin', 'python'), '#!/bin/sh\nexec ' + python + ' "$@"\n', { mode: 0o700 })
  const plugin = join(prefix, 'share/paperflow/dsh')
  await mkdir(plugin, { recursive: true })
  for (const name of ['package.json', 'index.js', 'model.js', 'client.js', 'cordis.patch.yml']) {
    await copyFile(new URL('../integrations/dsh/'+name, import.meta.url), join(plugin, name))
  }
  const installed = await import(pathToFileURL(join(plugin, 'index.js')))
  const backend = installed.desktopService()
  const proxy = createServer(backend.handler)
  t.after(() => { proxy.close(); backend.dispose() })
  await once(proxy.listen(0, '127.0.0.1'), 'listening')
  const home = await fetch('http://127.0.0.1:'+proxy.address().port+'/readpetal/')
  assert.equal(home.status, 200)
  assert.match(await home.text(), /全文与章节导读/)
})
