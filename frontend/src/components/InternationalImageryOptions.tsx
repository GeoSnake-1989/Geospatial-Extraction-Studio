import { useEffect, useState } from 'react'
import { Activity, ChevronDown } from 'lucide-react'
import { api } from '../api'
import { ReuseNotice } from './ReuseNotice'
import type { BoundingBox, InternationalSource, ImageryFilters, ImageryAvailability, ImagerySelection } from '../types'

const regions = ['auckland', 'bay-of-plenty', 'canterbury', 'chatham-islands', 'gisborne', 'hawkes-bay', 'manawatu-whanganui', 'marlborough', 'nelson', 'northland', 'otago', 'southland', 'taranaki', 'tasman', 'waikato', 'wellington', 'west-coast']

export function imagerySelectionKey(bounds: BoundingBox, source: InternationalSource, filters: ImageryFilters) {
  return `${source}:${bounds.west},${bounds.south},${bounds.east},${bounds.north}:${source === 'linz' ? filters.linz_region : source === 'sentinel2' ? `${filters.date_start}/${filters.date_end}/${filters.max_cloud_cover}` : ''}`
}

export function InternationalImageryOptions({ onStatus, bounds, source, filters, onFiltersChange, selected, onSelect }: {
  onStatus: (status: string) => void
  bounds: BoundingBox; source: InternationalSource; filters: ImageryFilters; onFiltersChange: (filters: ImageryFilters) => void
  selected: ImagerySelection | null; onSelect: (selection: ImagerySelection | null) => void
}) {
  const [availability, setAvailability] = useState<ImageryAvailability | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const key = imagerySelectionKey(bounds, source, filters)
  const cloudMaskEnabled = filters.cloud_mask !== false
  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false
    setLoading(true); setError(''); setAvailability(null); onSelect(null)
    const timer = window.setTimeout(() => {
      api.imageryAvailability(bounds, source, filters, controller.signal).then((result) => {
        if (!cancelled) setAvailability(result)
      }).catch((reason) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Could not check imagery coverage')
      }).finally(() => { if (!cancelled) setLoading(false) })
    }, 600)
    return () => { cancelled = true; controller.abort(); window.clearTimeout(timer) }
  }, [key, attempt])
  useEffect(() => {
    onStatus(loading ? 'Checking coverage…' : error ? 'Coverage check failed' :
      availability?.datasets.length ? availability.datasets.length + ' choices for this area' : 'No matching coverage')
  }, [loading, error, availability, onStatus])
  const current = selected?.selectionKey === key ? selected : null
  const choiceLabel = source === 'linz' ? 'LINZ survey' : source === 'swissimage' ? 'Acquisition year' : 'Acquisition date'
  return <>
    {source === 'linz' && <label className="field-label">LINZ region<div className="select-wrap"><select aria-label="LINZ region" value={filters.linz_region} onChange={(e) => onFiltersChange({ ...filters, linz_region: e.target.value })}>
      {regions.map((region) => <option key={region} value={region}>{region.split('-').map((part) => part[0].toUpperCase() + part.slice(1)).join(' ')}</option>)}
    </select><ChevronDown size={16} /></div><span className="field-hint">Select the region containing your rectangle. Only completed RGB aerial surveys are listed.</span></label>}
    {source === 'sentinel2' && <>
      <div className="coordinate-grid"><label><span>From date</span><input aria-label="From date" type="date" value={filters.date_start} onChange={(e) => onFiltersChange({ ...filters, date_start: e.target.value })} /></label><label><span>To date</span><input aria-label="To date" type="date" value={filters.date_end} onChange={(e) => onFiltersChange({ ...filters, date_end: e.target.value })} /></label></div>
      <label className="field-label">Maximum scene cloud cover (%)<input type="number" min={0} max={100} value={filters.max_cloud_cover} onChange={(e) => onFiltersChange({ ...filters, max_cloud_cover: Number(e.target.value) })} /><span className="field-hint">Search up to 366 days. Cloud cover is measured across each satellite scene.</span></label>
      <div className="cloud-mask-setting"><label><input type="checkbox" checked={cloudMaskEnabled} onChange={(e) => onFiltersChange({ ...filters, cloud_mask: e.target.checked })} /><span>Apply cloud mask</span></label><span className="field-hint">{cloudMaskEnabled ? 'Clouds and cloud shadows become transparent.' : 'Clouds and cloud shadows remain visible. Missing and invalid pixels stay transparent.'} Applies to the next extraction.</span></div>
    </>}
    <label className="field-label">{choiceLabel}<div className="select-wrap"><select aria-label={choiceLabel} value={current?.id || ''} disabled={loading || !availability?.datasets.length} onChange={(event) => {
      const item = availability?.datasets.find((dataset) => dataset.id === event.target.value)
      onSelect(item ? { ...item, selectionKey: key } : null)
    }}><option value="">Choose {source === 'linz' ? 'a survey' : source === 'swissimage' ? 'a year' : 'a date'} for this rectangle</option>
      {availability?.datasets.map((item) => <option key={item.id} value={item.id}>{item.title}{item.resolution_m == null ? '' : ` · ${item.resolution_m} m`}{item.coverage_percent == null ? '' : ` · ${item.coverage_percent}% footprint`}{item.cloud_cover == null ? '' : ` · ${item.cloud_cover.toFixed(1)}% scene cloud`}</option>)}
    </select><ChevronDown size={16} /></div></label>
    <div className={`naip-availability international-availability ${error ? 'error' : ''}`}>
      {loading ? <><Activity className="spin" size={14} /><span>Checking {source === 'linz' ? 'LINZ survey extents (first check can take a minute)' : 'published acquisitions'}…</span></> : error ? <><span>{error}</span><button onClick={() => setAttempt((value) => value + 1)}>Retry coverage check</button></> : <>
        <span>{availability?.datasets.length ? `${availability.datasets.length} choices intersect this rectangle.` : 'No imagery matches this location and filters.'}</span>
        <small>{availability?.note}</small>
      </>}
      <small>{source === 'sentinel2' ? `Satellite imagery · 10 m natural-color RGB. Cloud mask ${cloudMaskEnabled ? 'on' : 'off'}. Invalid pixels remain transparent. This export is a visual product, not quantitative surface reflectance.` : 'Natural-color RGB · source windows and source evidence are preserved. Gaps remain transparent.'}</small>
      {current && <ReuseNotice review={current} pendingTiles={source === 'linz'} />}
    </div>
  </>
}
