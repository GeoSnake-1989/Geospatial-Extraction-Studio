import assert from 'node:assert/strict'
import { createServer as createHttpServer } from 'node:http'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { createServer as createViteServer } from 'vite'
import { backendTarget, backendPortWatcher } from './backend-target.mjs'

test('recorded backend port overrides stale environment and rejects invalid records', () => {
  const directory = mkdtempSync(join(tmpdir(), 'ges-port-'))
  const path = join(directory, 'port')
  try {
    assert.equal(backendTarget(path), 'http://127.0.0.1:8000')
    assert.equal(backendTarget(path, '8003'), 'http://127.0.0.1:8003')
    writeFileSync(path, '8002\r\n')
    assert.equal(backendTarget(path, '8000'), 'http://127.0.0.1:8002')
    for (const invalid of ['0', '65536', '-1', '8002/other', 'http://example.com', '']) {
      writeFileSync(path, invalid)
      assert.equal(backendTarget(path, '8003'), 'http://127.0.0.1:8003')
    }
    assert.throws(() => backendTarget(path, '70000'), /between 1 and 65535/)
  } finally { rmSync(directory, { recursive: true, force: true }) }
})

test('running frontend reconnects when the launcher changes backend ports', { timeout: 20000 }, async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ges-proxy-'))
  const path = join(directory, 'port')
  const backends = []
  let vite
  try {
    for (const marker of ['original', 'replacement']) {
      const backend = createHttpServer((_req, response) => { response.setHeader('Content-Type', 'application/json'); response.end(JSON.stringify({ marker })) })
      await new Promise((resolve) => backend.listen(0, '127.0.0.1', resolve))
      backends.push(backend)
    }
    writeFileSync(path, String(backends[0].address().port))
    const reservation = createHttpServer()
    await new Promise((resolve) => reservation.listen(0, '127.0.0.1', resolve))
    const frontendPort = reservation.address().port
    await new Promise((resolve) => reservation.close(resolve))
    vite = await createViteServer({ configFile: false, root: directory, logLevel: 'silent', plugins: [backendPortWatcher(path, '8000')], server: { host: '127.0.0.1', port: frontendPort, strictPort: true } })
    await vite.listen()
    const read = async () => {
      const address = vite.httpServer?.address()
      if (!address || typeof address === 'string') throw new Error('Frontend restarting')
      return (await (await fetch(`http://127.0.0.1:${address.port}/api/health`)).json()).marker
    }
    assert.equal(await read(), 'original')
    writeFileSync(path, String(backends[1].address().port))
    let replacement = false
    const deadline = Date.now() + 12000
    while (Date.now() < deadline) {
      try { if (await read() === 'replacement') { replacement = true; break } } catch {}
      await new Promise((resolve) => setTimeout(resolve, 100))
    }
    assert.equal(replacement, true, 'The frontend kept proxying to the old backend')
  } finally {
    await vite?.close()
    await Promise.all(backends.map((backend) => new Promise((resolve) => backend.close(resolve))))
    rmSync(directory, { recursive: true, force: true })
  }
})
