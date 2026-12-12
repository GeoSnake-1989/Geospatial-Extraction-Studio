import type { BoundingBox, DatasetResult, GeoJSONBoundary, Job, OSMExportResult, OSMMapPreview, OSMOutputFormat, PlaceResult, StorageSummary } from './types'
import type { NAIPAvailability, NAIPBands, NAIPImageryResult, NAIPSelectionMode } from './types'
import type { ElevationSource, ImagerySource, NOAAAvailability, ExtractionLimits } from './types'
import type { InternationalSource, ImageryFilters, ImageryAvailability, ReuseReview } from './types'

class MissingJob extends Error {}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options)
  if (!response.ok) {
    if (response.status === 404 && url.includes('/jobs/')) throw new MissingJob()
    const body = await response.json().catch(() => ({ detail: response.statusText }))
    throw new Error(typeof body.detail === 'string' ? body.detail : 'The request could not be completed')
  }
  return response.json() as Promise<T>
}

import type { Project, Snapshot } from './components/WorkspaceTools'

async function binary(url: string, options: RequestInit) {
  const response = await fetch(url, options)
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the projection code and polygon, then try again.')
  }
  return response.blob()
}

export const api = {
  overlay: (id: string, params: URLSearchParams, signal: AbortSignal) => binary('/api/terrain/' + id + '/overlay?' + params, { signal }),
  review: () => request<{ reviewed: string; due: string; overdue: boolean; results: { id: string; label: string; kind: string; issues: string[]; retrospective?: string }[] }>('/api/reuse-review'),
  derived: (kind: string, id: string, epsg: number | null, boundary: GeoJSONBoundary | null, boundary_source: string, boundary_credit?: string) =>
    binary('/api/rasters/' + kind + '/' + id + '/package', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ epsg, boundary, boundary_source, boundary_credit }),
    }),
  projectLayers: (id: string) => request<{ terrain: DatasetResult | null; imagery: NAIPImageryResult | null; osm: OSMExportResult | null }>('/api/projects/' + id + '/layers'),
  projects: () => request<Project[]>('/api/projects'),
  saveProject: (snapshot: Snapshot) => request<Project>('/api/projects', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(snapshot),
  }),
  deleteProject: (id: string) => request('/api/projects/' + id, { method: 'DELETE' }),
  MissingJob,
  cancelJob: (id: string) => request('/api/jobs/' + id + '/cancel', { method: 'POST', signal: AbortSignal.timeout(15000) }),
  imageryAvailability: (bounds: BoundingBox, source: InternationalSource, filters: ImageryFilters, signal?: AbortSignal) => {
    const query = new URLSearchParams(Object.entries(bounds).map(([key, value]) => [key, String(value)]))
    query.set('source', source)
    if (source === 'linz') query.set('linz_region', filters.linz_region)
    if (source === 'sentinel2') {
      query.set('date_start', filters.date_start)
      query.set('date_end', filters.date_end)
      query.set('max_cloud_cover', String(filters.max_cloud_cover))
    }
    return request<ImageryAvailability>(`/api/imagery/availability?${query}`, { signal })
  },
  limits: (signal?: AbortSignal) => request<ExtractionLimits>('/api/limits', { signal }),
  health: () => request<{ status: string; service: string; providers: string[] }>('/api/health'),
  places: (query: string, scope: 'us' | 'world') =>
    request<PlaceResult[]>(`/api/places?q=${encodeURIComponent(query)}&scope=${scope}`),
  createElevationJob: (bounds: BoundingBox, previewSize: number, label: string, source: ElevationSource = 'usgs_seamless', noaaDatasetId?: number) =>
    request<Job<DatasetResult>>('/api/elevation/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bounds, preview_size: previewSize, label, source, noaa_dataset_id: source === 'noaa' ? noaaDatasetId : null }),
    }),
  elevationJob: (id: string, signal: AbortSignal) => request<Job<DatasetResult>>(`/api/elevation/jobs/${id}`, { signal }),
  datasets: (offset = 0) => request<DatasetResult[]>('/api/datasets?offset=' + offset),
  deleteDataset: (id: string) => request<{ message: string; id: string }>(`/api/datasets/${id}`, { method: 'DELETE' }),
  naipAvailability: (bounds: BoundingBox) => {
    const query = new URLSearchParams(Object.entries(bounds).map(([key, value]) => [key, String(value)]))
    return request<NAIPAvailability>(`/api/naip/availability?${query}`)
  },
  noaaReuse: (bounds: BoundingBox, kind: 'dem' | 'imagery', id: number, signal: AbortSignal) => {
    const query = new URLSearchParams(Object.entries(bounds).map(([key, value]) => [key, String(value)]))
    query.set('kind', kind)
    query.set('dataset_id', String(id))
    return request<ReuseReview>(`/api/noaa/availability?${query}`, { signal })
  },
  noaaAvailability: (bounds: BoundingBox, kind: 'dem' | 'imagery') => {
    const query = new URLSearchParams(Object.entries(bounds).map(([key, value]) => [key, String(value)]))
    query.set('kind', kind)
    return request<NOAAAvailability>(`/api/noaa/availability?${query}`)
  },
  createNAIPJob: (
    bounds: BoundingBox,
    label: string,
    selectionMode: NAIPSelectionMode,
    year: number | null,
    bands: NAIPBands,
    source: ImagerySource = 'naip',
    noaaDatasetId?: number,
    imagerySelectionId?: string,
    filters?: ImageryFilters,
  ) => request<Job<NAIPImageryResult>>('/api/naip/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      bounds,
      label,
      source,
      noaa_dataset_id: source === 'noaa' ? noaaDatasetId : null,
      imagery_selection_id: imagerySelectionId || null,
      linz_region: source === 'linz' ? filters?.linz_region : null,
      date_start: source === 'sentinel2' ? filters?.date_start : null,
      date_end: source === 'sentinel2' ? filters?.date_end : null,
      max_cloud_cover: filters?.max_cloud_cover ?? 20,
      cloud_mask: source === 'sentinel2' ? filters?.cloud_mask ?? true : true,
      selection_mode: source === 'naip' ? selectionMode : 'latest_complete',
      year: source === 'naip' && selectionMode === 'year' ? year : null,
      bands: ['linz', 'swissimage', 'sentinel2'].includes(source) ? 'rgb' : bands,
    }),
  }),
  naipJob: (id: string, signal: AbortSignal) => request<Job<NAIPImageryResult>>(`/api/naip/jobs/${id}`, { signal }),
  naipImagery: (offset = 0) => request<NAIPImageryResult[]>('/api/naip/imagery?offset=' + offset),
  deleteNAIPImagery: (id: string) => request<{ message: string; id: string; removed_files: boolean }>(`/api/naip/imagery/${id}`, { method: 'DELETE' }),
  createOSMJob: (
    bounds: BoundingBox,
    label: string,
    featureType: string,
    featureSubtype: string,
    boundary: GeoJSONBoundary | null,
    outputFormat: OSMOutputFormat,
    targetExportId: string | null,
  ) => request<Job<OSMExportResult>>('/api/osm/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      bounds,
      label,
      feature_type: featureType,
      feature_subtype: featureSubtype || null,
      boundary,
      output_format: outputFormat,
      target_export_id: targetExportId,
    }),
  }),
  osmJob: (id: string, signal: AbortSignal) => request<Job<OSMExportResult>>(`/api/osm/jobs/${id}`, { signal }),
  osmExports: (offset = 0) => request<OSMExportResult[]>('/api/osm/exports?offset=' + offset),
  osmPreview: (id: string) => request<OSMMapPreview>(`/api/osm/exports/${id}/preview`),
  deleteOSMExport: (id: string) => request<{ message: string; id: string; removed_files: boolean }>(`/api/osm/exports/${id}`, { method: 'DELETE' }),
  storage: () => request<StorageSummary>('/api/storage'),
  clearCache: () => request<{ message: string; removed: { files: number; bytes: number }; storage: StorageSummary }>('/api/cache', { method: 'DELETE' }),
}
