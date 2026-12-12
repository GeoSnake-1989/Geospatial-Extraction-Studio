import { useEffect, useState } from 'react'
import { api } from '../api'
import type { BoundingBox, DatasetResult, ElevationSource, GeoJSONBoundary, ImagerySource, NAIPImageryResult, OSMExportResult, OSMOutputFormat } from '../types'

export type Overlay = { url: string; imagery?: string; osm: boolean }
export type Snapshot = {
  boundary_source?: 'osm' | 'unknown'
  label: string; workflow: 'osm' | 'elevation' | 'naip'; bounds: BoundingBox; boundary: GeoJSONBoundary | null
  elevation_source: ElevationSource; imagery_source: ImagerySource; feature_type: string; feature_subtype: string
  terrain_id?: string; imagery_id?: string; osm_id?: string; preview_size: number; output_format: OSMOutputFormat
}
export type Project = Snapshot & { id: string; boundary_area: number | null }

export function ProjectTools({ snapshot, open }: { snapshot: Snapshot; open: (project: Project) => void }) {
  const [projects, setProjects] = useState<Project[]>([])
  const [message, setMessage] = useState('')
  useEffect(() => { api.projects().then(setProjects).catch(() => setMessage('Could not load saved projects.')) }, [])
  async function save() {
    try {
      const project = await api.saveProject(snapshot)
      setProjects(prev => [project, ...prev.filter(p => p.id !== project.id)])
      setMessage('Saved ' + project.label)
    } catch (e) { setMessage(String(e)) }
  }
  async function remove(project: Project) {
    if (!window.confirm('Remove project “' + project.label + '”? Its datasets will remain in the library.')) return
    try {
      await api.deleteProject(project.id)
      setProjects(prev => prev.filter(p => p.id !== project.id))
      setMessage('')
    } catch (e) { setMessage(String(e)) }
  }
  return <details className="studio-tools">
    <summary>Projects & saved areas</summary>
    <p>Save the area, active datasets and source choices on this computer. Survey and date choices require a fresh coverage check.</p>
    <button className="tool" onClick={save}>Save “{snapshot.label}”</button>
    {message && <p role="status">{message}</p>}
    {projects.map(p => <div className="tool-row" key={p.id}>
      <button className="tool" onClick={() => open(p)}>{p.label} · {p.workflow === 'naip' ? 'imagery' : p.workflow}<small>{p.bounds.west}, {p.bounds.south} · {p.boundary ? 'Polygon' : 'Rectangle'}</small></button>
      <button className="tool" aria-label={'Remove project ' + p.label} onClick={() => remove(p)}>×</button>
    </div>)}
  </details>
}

export function LayerTools({ dem, imagery, vectors, onChange }: {
  dem: DatasetResult; imagery: NAIPImageryResult[]; vectors: OSMExportResult[]; onChange: (overlay?: Overlay) => void
}) {
  const [image, setImage] = useState('')
  const [osm, setOsm] = useState('')
  const [message, setMessage] = useState('')
  const selectedImage = imagery.find(i => i.id === image)
  const selectedOSM = vectors.find(i => i.id === osm)
  useEffect(() => {
    onChange(undefined)
    setMessage('')
    if (!selectedImage && !selectedOSM) return
    const params = new URLSearchParams()
    if (selectedImage) params.set('imagery_id', selectedImage.id)
    if (selectedOSM) params.set('osm_id', selectedOSM.id)
    const controller = new AbortController()
    let url = ''
    setMessage('Aligning layers to the DEM…')
    api.overlay(dem.id, params, controller.signal).then(blob => {
      if (controller.signal.aborted) return
      url = URL.createObjectURL(blob)
      onChange({ url, imagery: selectedImage?.attribution || selectedImage?.provider, osm: !!selectedOSM })
      setMessage('')
    }).catch(e => { if (!controller.signal.aborted) setMessage(String(e)) })
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
      onChange(undefined)
    }
  }, [dem.id, selectedImage, selectedOSM, onChange])
  return <details className="studio-tools">
    <summary>Terrain layers{(selectedImage || selectedOSM) && ' · active'}</summary>
    <p>Aligned to {dem.label}. Only overlapping pixels and features appear.</p>
    <label>Imagery<select value={selectedImage?.id || ''} onChange={e => setImage(e.target.value)}>
      <option value="">Elevation colors</option>
      {imagery.map(i => <option key={i.id} value={i.id}>{i.label} · {i.product} · {i.acquisition_start?.slice(0,10) || i.years.join(', ')}</option>)}
    </select></label>
    {selectedImage && <p>{selectedImage.attribution || selectedImage.provider}</p>}
    <label>Vector overlay<select value={selectedOSM?.id || ''} onChange={e => setOsm(e.target.value)}>
      <option value="">No features</option>
      {vectors.map(i => <option key={i.id} value={i.id}>{i.label} · {i.feature_type} · {i.feature_count}</option>)}
    </select></label>
    {selectedOSM && <p>© OpenStreetMap contributors · ODbL · first 2,000 features</p>}
    <p role="status">{message}</p>
  </details>
}

export function ExportTools({ item, kind, boundary, boundarySource }: {
  boundarySource: 'osm' | 'unknown'
  item: DatasetResult | NAIPImageryResult; kind: 'terrain' | 'imagery'; boundary: GeoJSONBoundary | null
}) {
  const [epsg, setEpsg] = useState('')
  const [clip, setClip] = useState<GeoJSONBoundary | null>(null)
  const [message, setMessage] = useState('')
  const [working, setWorking] = useState(false)
  const [badFile, setBadFile] = useState(false)
  const [credit, setCredit] = useState('')
  const [useBoundary, setUseBoundary] = useState(false)
  async function load(file?: File) {
    setCredit('')
    setBadFile(!!file)
    setClip(null)
    setMessage('')
    if (!file) return
    try {
      if (file.size > 5000000) throw new Error('Choose a GeoJSON file under 5 MB.')
      const data = JSON.parse(await file.text())
      const geometry = data.type === 'Feature' ? data.geometry : data
      if (!['Polygon', 'MultiPolygon'].includes(geometry.type) || data.crs) throw new Error('Use a single WGS84 Polygon or MultiPolygon geometry or feature.')
      setBadFile(false)
      setClip(geometry)
      setUseBoundary(false)
    } catch (e) { setMessage(String(e)) }
  }
  async function download() {
    setWorking(true)
    setMessage('Preparing the GeoTIFF and source records…')
    try {
      const blob = await api.derived(kind, item.id, epsg ? Number(epsg) : null, useBoundary && boundary ? boundary : clip,
        useBoundary && boundary ? boundarySource : clip ? 'upload' : 'unknown',
        clip && !(useBoundary && boundary) ? credit.trim() || undefined : undefined)
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = item.id + '_derived.zip'
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(link.href), 60000)
      setMessage('Package ready.')
    } catch (e) { setMessage(String(e)) }
    finally { setWorking(false) }
  }
  return <details className="studio-tools">
    <summary>Reproject or clip raster</summary>
    <p>Export a copy of {item.label} · {item.product}. Vertical units and datum stay unchanged.</p>
    <label>Horizontal EPSG code<input type="number" aria-label="Horizontal EPSG code" min="1" placeholder="Keep source CRS" value={epsg} onChange={e => setEpsg(e.target.value)} /></label>
    <label>Clip polygon · WGS84 GeoJSON<input type="file" accept=".geojson,.json" onChange={e => load(e.target.files?.[0])} /></label>
    {boundary && <label><input type="checkbox" checked={useBoundary} onChange={e => setUseBoundary(e.target.checked)} /> Use selected place boundary</label>}
    {useBoundary && boundary ? <p>{boundarySource === 'osm' ? 'Boundary © OpenStreetMap contributors · ODbL 1.0' : 'Boundary source unknown. Verify rights before sharing.'}</p>
      : clip && <label>Boundary source, credit and license<input maxLength={500} value={credit} onChange={e => setCredit(e.target.value)} placeholder="Optional · included in ZIP" /></label>}
    <button className="tool" disabled={working || badFile || (!!epsg && (!Number.isInteger(Number(epsg)) || Number(epsg) < 1)) || (!epsg && !clip && !(boundary && useBoundary))} onClick={download}>Download derived ZIP</button>
    <p role="status">{message}</p>
  </details>
}
