import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { backendPortFile, backendPortWatcher } from './scripts/backend-target.mjs'

const portFile = backendPortFile(import.meta.url)

export default defineConfig(({ mode }) => {
  const environment = loadEnv(mode, '.', '')
  return {
    plugins: [react(), backendPortWatcher(portFile, environment.GES_BACKEND_PORT)],
    build: {
      modulePreload: { polyfill: false },
    },
    server: {
      host: '127.0.0.1',
      port: 5173,
      strictPort: true,
    },
  }
})
