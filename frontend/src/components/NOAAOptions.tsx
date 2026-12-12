import { useEffect, useState } from 'react'
import { Activity, ChevronDown } from 'lucide-react'
import { api } from '../api'
import { ReuseNotice } from './ReuseNotice'
import type { BoundingBox, NOAAAvailability, NOAASelection } from '../types'

export function noaaSelectionKey(bounds: BoundingBox, kind: 'dem' | 'imagery') {
  return `${kind}:${bounds.west},${bounds.south},${bounds.east},${bounds.north}`
}

export function NOAAOptions({ onStatus, bounds, kind, selected, onSelect }: {
  onStatus: (status: string) => void
  bounds: BoundingBox
  kind: 'dem' | 'imagery'
  selected: NOAASelection | null
  onSelect: (selection: NOAASelection | null) => void
}) {
  const [availability, setAvailability] = useState<NOAAAvailability | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const selectionKey = noaaSelectionKey(bounds, kind)
  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError('')
    setAvailability(null)
    onSelect(null)
    const timer = window.setTimeout(() => {
      api.noaaAvailability(bounds, kind).then((result) => {
        if (!cancelled) setAvailability(result)
      }).catch((reason) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Could not check NOAA coverage')
      }).finally(() => {
        if (!cancelled) setLoading(false)
      })
    }, 500)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [selectionKey, attempt])
  useEffect(() => {
    onStatus(loading ? 'Checking coverage…' : error ? 'Coverage check failed' :
      availability?.datasets.length ? availability.datasets.length + ' choices for this area' : 'No matching coverage')
  }, [loading, error, availability, onStatus])
  const current = selected?.selectionKey === selectionKey ? selected : null
  useEffect(() => {
    if (!current || current.export_blocked !== undefined) return
    const controller = new AbortController()
    api.noaaReuse(bounds, kind, current.id, controller.signal).then(review => {
      if (!controller.signal.aborted) onSelect({ ...current, ...review })
    }).catch(() => {
      if (!controller.signal.aborted) onSelect({ ...current, export_blocked: 'Could not check NOAA terms. Select the survey again to retry.' })
    })
    return () => controller.abort()
  }, [current, selectionKey, kind, onSelect])
  return <>
    <label className="field-label">NOAA survey
      <div className="select-wrap"><select aria-label="NOAA survey" value={current?.id || ''} disabled={loading || !availability?.datasets.length} onChange={(event) => {
        const dataset = availability?.datasets.find((item) => item.id === Number(event.target.value))
        onSelect(dataset ? { ...dataset, selectionKey } : null)
      }}>
        <option value="">Choose a survey for this rectangle</option>
        {availability?.datasets.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
      </select><ChevronDown size={16} /></div>
      <span className="field-hint">One survey per extract. Dates, resolution, and coverage vary by survey.</span>
    </label>
    <div className={`naip-availability ${error ? 'error' : ''}`}>
      {loading ? <><Activity className="spin" size={14} /><span>Checking NOAA survey footprints…</span></> : error ? <><span>{error}</span><button className="tool" onClick={() => setAttempt(n => n + 1)}>Retry NOAA coverage</button></> : <>
        <span>{availability?.datasets.length ? `${availability.datasets.length} surveys intersect this area.` : 'No supported NOAA raster surveys found here.'}</span>
        <small>{availability?.note}</small>
        <small>Native spacing · up to {availability?.max_output_pixels.toLocaleString()} output pixels and {availability?.max_tiles} source tiles. Gaps remain NoData.</small>
      </>}
      {current && <ReuseNotice review={current} pendingTiles />}
      {current?.metadata_url?.startsWith('https://') && <a href={current.metadata_url} target="_blank" rel="noreferrer">Survey metadata and use terms</a>}
    </div>
  </>
}
