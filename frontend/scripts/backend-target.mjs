import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export function backendPortFile(configUrl) {
  return fileURLToPath(new URL('../.ges-backend-port', configUrl))
}

export function backendTarget(portFile, fallback = '8000') {
  const validPort = (value) => /^\d+$/.test(value) && Number(value) >= 1 && Number(value) <= 65535
  try {
    const recorded = readFileSync(portFile, 'utf8').trim()
    if (validPort(recorded)) return `http://127.0.0.1:${Number(recorded)}`
  } catch {
    // A directly started frontend may not have a launcher port record yet.
  }
  const configured = String(fallback).trim()
  if (!validPort(configured)) throw new Error('GES_BACKEND_PORT must be between 1 and 65535')
  return `http://127.0.0.1:${Number(configured)}`
}

export function backendPortWatcher(portFile, fallback) {
  return {
    name: 'studio-backend-port',
    config() {
      return { server: { proxy: { '/api': backendTarget(portFile, fallback) } } }
    },
    configureServer(server) {
      const initialTarget = backendTarget(portFile, fallback)
      const changed = (path) => {
        if (resolve(path) === resolve(portFile) && backendTarget(portFile, fallback) !== initialTarget) {
          void server.restart().catch((error) => server.config.logger.error(`Backend reconnection failed: ${error.message}`))
        }
      }
      server.watcher.add(portFile)
      server.watcher.on('add', changed)
      server.watcher.on('change', changed)
      server.watcher.on('unlink', changed)
      server.httpServer?.once('close', () => {
        server.watcher.off('add', changed)
        server.watcher.off('change', changed)
        server.watcher.off('unlink', changed)
      })
    },
  }
}
