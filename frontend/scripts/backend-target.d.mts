import type { Plugin } from 'vite'

export function backendPortFile(configUrl: string): string
export function backendTarget(portFile: string, fallback?: string): string
export function backendPortWatcher(portFile: string, fallback?: string): Plugin
