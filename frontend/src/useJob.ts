import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Job } from './types'

export function useJob<T>(read: (id: string, signal: AbortSignal) => Promise<Job<T>>, complete: (result: T) => void) {
  const [job, setJob] = useState<Job<T> | null>(null)
  const [warning, setWarning] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [stopping, setStopping] = useState(false)
  const onComplete = useRef(complete)
  useEffect(() => { onComplete.current = complete }, [complete])
  const busy = !!job && !['completed', 'cancelled', 'failed'].includes(job.state)
  const id = job?.id
  useEffect(() => {
    setWarning('')
    setStopping(false)
    if (!busy || !id) return
    const controller = new AbortController()
    let failures = 0
    let timer: number
    const poll = async () => {
      let next: Job<T>
      try {
        next = await read(id, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
      } catch (e) {
        if (controller.signal.aborted) return
        if (e instanceof api.MissingJob) {
          setJob({ id, state: 'failed', progress: 0, message: 'Job unavailable', error: 'The service lost this job. Check saved datasets before starting again.' })
          return
        }
        setWarning('Progress unavailable. Reconnecting…')
        timer = window.setTimeout(poll, Math.min(15000, 1000 * 2 ** failures++))
        return
      }
      if (controller.signal.aborted) return
      failures = 0
      setWarning('')
      setJob(next)
      if (next.state === 'completed' && next.result) onComplete.current(next.result)
      else if (!['completed', 'failed', 'cancelled'].includes(next.state)) timer = window.setTimeout(poll, 900)
    }
    timer = window.setTimeout(poll, 500)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [busy, id, attempt, read])
  const cancel = async () => {
    if (!id || !busy) return
    setStopping(true)
    try { await api.cancelJob(id) }
    catch { setStopping(false); setWarning('Could not request cancellation. Check the connection and try again.') }
  }
  return { job, setJob, busy, warning, cancel, stopping, retry: () => setAttempt(value => value + 1) }
}
