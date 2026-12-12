import { FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import {
  Activity,
  Archive,
  Box,
  ChevronDown,
  Database,
  Download,
  FileText,
  HardDrive,
  Images,
  Map,
  MapPin,
  Mountain,
  Search,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { api } from './api'
import { MapSelector } from './components/MapSelector'
import { SavedReview } from './components/SavedReview'
import type { Overlay } from './components/WorkspaceTools'
import { ReuseNotice } from './components/ReuseNotice'
import { NOAAOptions, noaaSelectionKey } from './components/NOAAOptions'
import { InternationalImageryOptions, imagerySelectionKey } from './components/InternationalImageryOptions'
import { ProjectTools, LayerTools, ExportTools, type Project } from './components/WorkspaceTools'
import { useJob } from './useJob'
import { TerrainViewer, supportsTerrain } from './components/TerrainViewer'
import type { ColorRamp } from './components/TerrainScene'
import { demoDataset } from './demo'
import type { BoundingBox, DatasetResult, GeoJSONBoundary, OSMExportResult, OSMMapPreview, OSMOutputFormat, PlaceResult, StorageSummary } from './types'
import type { NAIPAvailability, NAIPBands, NAIPImageryResult, NAIPSelectionMode } from './types'
import type { ElevationSource, ImagerySource, NOAASelection, ExtractionLimits } from './types'
import type { InternationalSource, ImageryFilters, ImagerySelection } from './types'

type Workflow = 'elevation' | 'osm' | 'naip'

const defaultBounds: BoundingBox = { west: -82.61, south: 27.91, east: -82.49, north: 28.01 }
const imageryNames: Record<ImagerySource, string> = { naip: 'USDA NAIP / FSA', noaa: 'NOAA Digital Coast', linz: 'LINZ imagery', swissimage: 'swisstopo SWISSIMAGE', sentinel2: 'Copernicus Sentinel-2' }
const featureTypes = [
  'aerialway', 'aeroway', 'amenity', 'barrier', 'boundary', 'building', 'craft',
  'emergency', 'geological', 'highway', 'historic', 'landuse', 'leisure', 'man_made',
  'military', 'natural', 'office', 'place', 'power', 'public_transport', 'railway',
  'route', 'shop', 'sport', 'telecom', 'tourism', 'waterway',
]
const subtypeOptions: Record<string, string[]> = {
  aerialway: ['cable_car', 'gondola', 'chair_lift', 'drag_lift', 'goods'],
  aeroway: ['aerodrome', 'runway', 'taxiway', 'helipad', 'apron'],
  amenity: ['school', 'hospital', 'restaurant', 'cafe', 'bank', 'parking', 'place_of_worship', 'fuel', 'fire_station', 'police', 'library', 'bar', 'fast_food', 'pharmacy'],
  barrier: ['fence', 'wall', 'gate', 'bollard', 'hedge', 'kerb'],
  boundary: ['administrative', 'protected_area', 'national_park', 'postal_code'],
  building: ['yes', 'residential', 'commercial', 'industrial', 'retail', 'school', 'church'],
  craft: ['carpenter', 'electrician', 'plumber', 'brewery', 'winery', 'tailor'],
  emergency: ['fire_hydrant', 'phone', 'ambulance_station', 'defibrillator'],
  geological: ['outcrop', 'moraine', 'palaeontological_site'],
  highway: ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'residential', 'service', 'unclassified', 'footway', 'cycleway', 'path', 'bus_stop'],
  historic: ['building', 'memorial', 'monument', 'archaeological_site', 'castle'],
  landuse: ['residential', 'commercial', 'industrial', 'retail', 'forest', 'grass', 'farmland'],
  leisure: ['park', 'pitch', 'sports_centre', 'playground', 'garden', 'marina'],
  man_made: ['tower', 'mast', 'pier', 'bridge', 'water_tower', 'storage_tank'],
  military: ['base', 'barracks', 'checkpoint', 'danger_area'],
  natural: ['water', 'wood', 'wetland', 'beach', 'scrub', 'tree', 'coastline'],
  office: ['government', 'company', 'lawyer', 'estate_agent', 'insurance'],
  place: ['city', 'town', 'village', 'hamlet', 'suburb', 'neighbourhood'],
  power: ['tower', 'pole', 'line', 'minor_line', 'substation', 'generator', 'plant'],
  public_transport: ['platform', 'station', 'stop_position', 'stop_area'],
  railway: ['rail', 'tram', 'subway', 'station', 'halt', 'level_crossing'],
  route: ['bus', 'road', 'bicycle', 'hiking', 'ferry', 'train', 'tram'],
  shop: ['supermarket', 'convenience', 'clothes', 'mall', 'bakery', 'car', 'hardware'],
  sport: ['soccer', 'baseball', 'basketball', 'tennis', 'swimming', 'golf'],
  telecom: ['exchange', 'mast', 'data_center', 'antenna'],
  tourism: ['hotel', 'motel', 'attraction', 'museum', 'viewpoint', 'camp_site'],
  waterway: ['river', 'stream', 'canal', 'drain', 'ditch', 'dock'],
}

function areaKm2(bounds: BoundingBox) {
  const center = ((bounds.south + bounds.north) / 2) * (Math.PI / 180)
  return Math.abs((bounds.east - bounds.west) * 111.32 * Math.cos(center) * (bounds.north - bounds.south) * 110.574)
}

function Stat({ label, value, suffix = '' }: { label: string; value: string | number; suffix?: string }) {
  return <div className="stat"><span>{label}</span><strong>{value}{suffix}</strong></div>
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`
}

const osmOutputFormatLabels: Record<OSMOutputFormat, string> = {
  openfilegdb: 'OpenFileGDB',
  geopackage: 'GeoPackage',
}

function osmOutputFormatFor(item: OSMExportResult): OSMOutputFormat {
  if (item.output_format) return item.output_format
  return item.files.geodatabase.toLowerCase().endsWith('.gpkg') ? 'geopackage' : 'openfilegdb'
}

export default function App() {
  const [workflow, setWorkflow] = useState<Workflow>('elevation')
  const [bounds, setBounds] = useState<BoundingBox>(defaultBounds)
  const [boundary, setBoundary] = useState<GeoJSONBoundary | null>(null)
  const [boundaryArea, setBoundaryArea] = useState<number | null>(null)
  const [query, setQuery] = useState('')
  const [places, setPlaces] = useState<PlaceResult[]>([])
  const [searching, setSearching] = useState(false)
  const [label, setLabel] = useState('Tampa Bay study area')
  const [previewSize, setPreviewSize] = useState(96)
  const [elevationSource, setElevationSource] = useState<ElevationSource>('usgs_seamless')
  const [imagerySource, setImagerySource] = useState<ImagerySource>('naip')
  const [internationalSelection, setInternationalSelection] = useState<ImagerySelection | null>(null)
  const [imageryFilters, setImageryFilters] = useState<ImageryFilters>(() => ({
    linz_region: 'auckland', date_start: new Date(Date.now() - 90 * 86400000).toISOString().slice(0, 10),
    date_end: new Date().toISOString().slice(0, 10), max_cloud_cover: 20, cloud_mask: true,
  }))
  const [noaaDem, setNOAADem] = useState<NOAASelection | null>(null)
  const [noaaImagery, setNOAAImagery] = useState<NOAASelection | null>(null)
  const [naipSelectionMode, setNAIPSelectionMode] = useState<NAIPSelectionMode>('latest_complete')
  const [naipYear, setNAIPYear] = useState<number | null>(null)
  const [naipBands, setNAIPBands] = useState<NAIPBands>('rgb')
  const [naipAvailability, setNAIPAvailability] = useState<NAIPAvailability | null>(null)
  const [naipAvailabilityLoading, setNAIPAvailabilityLoading] = useState(false)
  const [catalogStatus, setCatalogStatus] = useState('')
  const [naipCheck, setNAIPCheck] = useState(0)
  const [naipAvailabilityError, setNAIPAvailabilityError] = useState('')
  const [featureType, setFeatureType] = useState('building')
  const [featureSubtype, setFeatureSubtype] = useState('')
  const [outputFormat, setOutputFormat] = useState<OSMOutputFormat>('openfilegdb')
  const [targetExportId, setTargetExportId] = useState('')
  const [active, setActive] = useState<DatasetResult>(demoDataset)
  const [activeNAIP, setActiveNAIP] = useState<NAIPImageryResult | null>(null)
  const [activeOSM, setActiveOSM] = useState<OSMExportResult | null>(null)
  const [osmPreview, setOSMPreview] = useState<OSMMapPreview | null>(null)
  const [osmPreviewLoading, setOSMPreviewLoading] = useState(false)
  const [osmPreviewError, setOSMPreviewError] = useState('')
  const [recent, setRecent] = useState<DatasetResult[]>([])
  const [recentNAIP, setRecentNAIP] = useState<NAIPImageryResult[]>([])
  const [recentOSM, setRecentOSM] = useState<OSMExportResult[]>([])
  const refreshStorage = () => api.storage().then(setStorage).catch(() => undefined)
  const terrain = useJob(api.elevationJob, result => {
    setActive(result)
    setRecent(items => [result, ...items.filter(item => item.id !== result.id)])
    void refreshStorage()
  })
  const imagery = useJob(api.naipJob, result => {
    setActiveNAIP(result)
    setRecentNAIP(items => [result, ...items.filter(item => item.id !== result.id)])
    void refreshStorage()
  })
  const vectors = useJob(api.osmJob, result => {
    setActiveOSM(result)
    setRecentOSM(items => [result, ...items.filter(item => item.id !== result.id)])
    void refreshStorage()
  })
  const [submitting, setSubmitting] = useState(false)
  const [has3D, setHas3D] = useState(supportsTerrain)
  const [flat, setFlat] = useState(false)
  const noGL = useCallback(() => setHas3D(false), [])
  const [expanded, setExpanded] = useState(false)
  const [split, setSplit] = useState(39)
  const [overlay, setOverlay] = useState<Overlay>()
  const [boundarySource, setBoundarySource] = useState<'osm' | 'unknown'>('unknown')
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setExpanded(false); setStorageOpen(false) }
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [])
  const [error, setError] = useState('')
  const [backendOnline, setBackendOnline] = useState(false)
  const [limits, setLimits] = useState<ExtractionLimits | null>(null)
  const [limitsError, setLimitsError] = useState('')
  const [limitsAttempt, setLimitsAttempt] = useState(0)
  const [storage, setStorage] = useState<StorageSummary | null>(null)
  const [storageOpen, setStorageOpen] = useState(false)
  const [storageBusy, setStorageBusy] = useState(false)
  const [storageMessage, setStorageMessage] = useState('')
  const [exaggeration, setExaggeration] = useState(1)
  const [wireframe, setWireframe] = useState(false)
  const [showSeaLevel, setShowSeaLevel] = useState(true)
  const [colorRamp, setColorRamp] = useState<ColorRamp>('topographic')
  const selectedArea = useMemo(() => workflow === 'osm' && boundaryArea != null ? boundaryArea : areaKm2(bounds), [workflow, boundaryArea, bounds])
  const current = workflow === 'elevation' ? terrain : workflow === 'naip' ? imagery : vectors
  const currentJob = current.job
  const usingNOAA = workflow === 'elevation' ? elevationSource === 'noaa' : workflow === 'naip' && imagerySource === 'noaa'
  const internationalSource = ['linz', 'swissimage', 'sentinel2'].includes(imagerySource) ? imagerySource as InternationalSource : null
  const internationalReady = Boolean(internationalSource && internationalSelection?.export_blocked === null && internationalSelection.selectionKey === imagerySelectionKey(bounds, internationalSource, imageryFilters))
  const worldwideSearch = workflow === 'osm' || (workflow === 'naip' && Boolean(internationalSource))
  const noaaSelection = workflow === 'elevation' ? noaaDem : noaaImagery
  const noaaReady = Boolean(noaaSelection?.export_blocked === null && noaaSelection.selectionKey === noaaSelectionKey(bounds, workflow === 'elevation' ? 'dem' : 'imagery'))
  const rasterLimit = !limits || workflow === 'osm' ? null : workflow === 'elevation' ? limits.elevation[elevationSource] : limits.imagery[imagerySource]
  const rasterBudget = rasterLimit ? `Up to ${rasterLimit.max_area_km2.toLocaleString()} km² · ${(rasterLimit.max_output_pixels / 1_000_000).toLocaleString()} million output pixels. Native spacing and coverage may reduce the available area.` : limitsError ? 'Extraction settings unavailable.' : 'Loading extraction limits…'

  useEffect(() => {
    let cancelled = false
    let retryTimer: number | undefined
    let requestTimer: number | undefined
    let controller: AbortController | undefined
    const loadLimits = async () => {
      controller = new AbortController()
      requestTimer = window.setTimeout(() => controller?.abort(), 10000)
      try {
        const settings = await api.limits(controller.signal)
        if (cancelled) return
        setLimits(settings)
        setLimitsError('')
        setBackendOnline(true)
      } catch {
        if (cancelled) return
        setLimitsError('Cannot load extraction settings. Restart the Studio backend if it was recently updated. Reconnecting automatically…')
        retryTimer = window.setTimeout(loadLimits, 5000)
      } finally {
        window.clearTimeout(requestTimer)
      }
    }
    void loadLimits()
    return () => {
      cancelled = true
      window.clearTimeout(retryTimer)
      window.clearTimeout(requestTimer)
      controller?.abort()
    }
  }, [limitsAttempt])

  useEffect(() => {
    api.health().then(() => setBackendOnline(true)).catch(() => setBackendOnline(false))
    api.datasets().then(setRecent).catch(() => undefined)
    api.naipImagery().then((items) => {
      setRecentNAIP(items)
      if (items.length) setActiveNAIP(items[0])
    }).catch(() => undefined)
    api.osmExports().then((items) => {
      setRecentOSM(items)
      if (items.length) setActiveOSM(items[0])
    }).catch(() => undefined)
    api.storage().then(setStorage).catch(() => undefined)
  }, [])

  useEffect(() => {
    if (workflow !== 'osm' || !activeOSM) {
      setOSMPreview(null)
      setOSMPreviewLoading(false)
      setOSMPreviewError('')
      return
    }
    let cancelled = false
    setOSMPreview(null)
    setOSMPreviewLoading(true)
    setOSMPreviewError('')
    api.osmPreview(activeOSM.id).then((preview) => {
      if (!cancelled) setOSMPreview(preview)
    }).catch((reason) => {
      if (!cancelled) setOSMPreviewError(reason instanceof Error ? reason.message : 'Could not load extracted features')
    }).finally(() => {
      if (!cancelled) setOSMPreviewLoading(false)
    })
    return () => { cancelled = true }
  }, [workflow, activeOSM?.id, activeOSM?.feature_count])

  useEffect(() => {
    if (workflow !== 'naip' || imagerySource !== 'naip' || !limits) return
    if (areaKm2(bounds) > limits.imagery.naip.max_area_km2) {
      setNAIPAvailability(null)
      setNAIPAvailabilityLoading(false)
      setNAIPAvailabilityError(`Select an area no larger than ${limits.imagery.naip.max_area_km2.toLocaleString()} km² to check NAIP coverage.`)
      return
    }
    let cancelled = false
    setNAIPAvailabilityLoading(true)
    setNAIPAvailabilityError('')
    const timer = window.setTimeout(() => {
      api.naipAvailability(bounds).then((availability) => {
        if (cancelled) return
        setNAIPAvailability(availability)
        setNAIPYear((current) => availability.years.some((item) => item.year === current && item.fully_covered)
          ? current
          : availability.latest_complete_year)
      }).catch((reason) => {
        if (!cancelled) {
          setNAIPAvailability(null)
          setNAIPAvailabilityError(reason instanceof Error ? reason.message : 'Could not check NAIP availability')
        }
      }).finally(() => {
        if (!cancelled) setNAIPAvailabilityLoading(false)
      })
    }, 500)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [workflow, imagerySource, limits, naipCheck, bounds.east, bounds.north, bounds.south, bounds.west])

  const switchWorkflow = (next: Workflow) => {
    setWorkflow(next)
    setPlaces([])
    setError('')
  }

  const searchPlaces = async (event: FormEvent) => {
    event.preventDefault()
    if (query.trim().length < 2) return
    setSearching(true)
    setError('')
    try {
      setPlaces(await api.places(query.trim(), worldwideSearch ? 'world' : 'us'))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Place search failed')
    } finally {
      setSearching(false)
    }
  }

  const selectPlace = (place: PlaceResult) => {
    setBounds({
      west: Number(place.bounds.west.toFixed(6)), south: Number(place.bounds.south.toFixed(6)),
      east: Number(place.bounds.east.toFixed(6)), north: Number(place.bounds.north.toFixed(6)),
    })
    const nextBoundary = workflow === 'osm' ? place.boundary || null : null
    setBoundary(nextBoundary)
    setBoundarySource(place.boundary_source || 'unknown')
    setBoundaryArea(nextBoundary ? place.boundary_area_km2 || null : null)
    setLabel(place.name.split(',').slice(0, 2).join(','))
    setPlaces([])
    setQuery(place.name.split(',')[0])
  }

  const selectTargetExport = (exportId: string) => {
    setTargetExportId(exportId)
    const target = recentOSM.find((item) => item.id === exportId)
    if (target) {
      setActiveOSM(target)
      setOutputFormat(osmOutputFormatFor(target))
      setLabel(target.label)
    }
  }

  const selectedNAIPYear = naipSelectionMode === 'latest_per_tile' ? undefined : naipAvailability?.years.find((item) => item.year === (
    naipSelectionMode === 'latest_complete' ? naipAvailability.latest_complete_year : naipYear
  ))
  const naipNeedsYear = naipAvailability && naipSelectionMode !== 'latest_per_tile' && !selectedNAIPYear
  const naipLicense = naipSelectionMode === 'latest_per_tile' ? naipAvailability : selectedNAIPYear
  const naipBlocked = naipLicense?.export_blocked
  const naipEstimatedPixels = naipSelectionMode === 'latest_per_tile'
    ? naipAvailability?.latest_per_tile_estimated_pixels || 0
    : selectedNAIPYear?.estimated_pixels || 0
  const naipSizeTooLarge = Boolean(
    naipAvailability && naipEstimatedPixels > naipAvailability.max_output_pixels,
  )

  const selectionUnavailable = (usingNOAA && !noaaReady)
    || (workflow === 'naip' && internationalSource !== null && !internationalReady)
    || (workflow === 'naip' && imagerySource === 'naip' && (naipAvailabilityLoading || !naipAvailability
      || !!naipNeedsYear || naipBlocked !== null || naipSizeTooLarge))

  const openProject = async (project: Project) => {
    let layers
    try { layers = await api.projectLayers(project.id) }
    catch { setError('Could not reopen the saved project. Check the local service.'); return }
    switchWorkflow(project.workflow)
    setBounds(project.bounds)
    setLabel(project.label)
    setBoundary(project.boundary)
    setBoundarySource(project.boundary_source || 'unknown')
    setBoundaryArea(project.boundary_area)
    setElevationSource(project.elevation_source)
    setImagerySource(project.imagery_source)
    setPreviewSize(project.preview_size)
    setFeatureType(project.feature_type)
    setFeatureSubtype(project.feature_subtype)
    setOutputFormat(project.output_format)
    setTargetExportId('')
    setQuery('')
    setNOAADem(null)
    setNOAAImagery(null)
    setInternationalSelection(null)
    const { terrain: dem, imagery: image, osm } = layers
    if (dem) setRecent(prev => [dem, ...prev.filter(i => i.id !== dem.id)])
    if (image) setRecentNAIP(prev => [image, ...prev.filter(i => i.id !== image.id)])
    if (osm) setRecentOSM(prev => [osm, ...prev.filter(i => i.id !== osm.id)])
    setActive(dem || demoDataset)
    setActiveNAIP(image || null)
    setActiveOSM(osm || null)
    if ((project.terrain_id && !dem) || (project.imagery_id && !image) || (project.osm_id && !osm)) {
      setError('Area restored. One or more datasets are missing from the library.')
    }
  }

  type Task = { title: string; workflow: Workflow; run: () => Promise<void> }
  const [queue, setQueue] = useState<Task[]>([])
  const [batch, setBatch] = useState<Workflow | null>(null)
  const batchJob = batch === 'osm' ? vectors.job : batch === 'naip' ? imagery.job : terrain.job
  const [previousJob, setPreviousJob] = useState('')
  const startNext = () => {
    const task = queue[0]
    if (!task) { setBatch(null); return }
    const previous = task.workflow === 'osm' ? vectors.job : task.workflow === 'naip' ? imagery.job : terrain.job
    setPreviousJob(previous?.id || '')
    setQueue(queue.slice(1))
    setBatch(task.workflow)
    switchWorkflow(task.workflow)
    void task.run()
  }
  useEffect(() => {
    if (!batch || !batchJob || batchJob.id === previousJob || submitting) return
    if (batchJob.state === 'completed') startNext()
    else if (['cancelled', 'failed'].includes(batchJob.state)) setBatch(null)
  }, [batchJob, batch, previousJob, submitting])

  const extract = async (enqueue = false) => {
    setError('')
    if (bounds.west >= bounds.east || bounds.south >= bounds.north || bounds.south < -90 || bounds.north > 90 || bounds.west < -180 || bounds.east > 180)
      return setError('Enter a valid WGS84 rectangle with west below east and south below north.')
    if (!limits) return setError('Wait for the Studio extraction limits to load.')
    if (usingNOAA && !noaaReady) return setError('Choose a NOAA survey for the current rectangle.')
    if (workflow === 'naip' && internationalSource && !internationalReady) return setError('Choose an acquisition for the current rectangle and filters.')
    if (rasterLimit && selectedArea > rasterLimit.max_area_km2) return setError(`Select an area no larger than ${rasterLimit.max_area_km2.toLocaleString()} km².`)
    if (workflow === 'naip' && imagerySource === 'naip' && (naipAvailabilityLoading || !naipAvailability)) {
      return setError(naipAvailabilityError || 'Wait for the NAIP coverage check to finish.')
    }
    if (workflow === 'naip' && imagerySource === 'naip' && naipSelectionMode === 'latest_complete' && !naipAvailability?.latest_complete_year) {
      return setError('No single published NAIP year completely covers this area.')
    }
    if (workflow === 'naip' && imagerySource === 'naip' && naipSelectionMode === 'year' && !naipYear) {
      return setError('Choose a NAIP acquisition year.')
    }
    if (workflow === 'naip' && imagerySource === 'naip' && naipSizeTooLarge) {
      return setError(`Reduce the area below the ${(naipAvailability?.max_output_pixels || 0).toLocaleString()}-pixel safety limit.`)
    }
    if (workflow === 'osm' && !boundary && selectedArea > limits.osm.max_rectangle_area_km2) return setError(`Draw a rectangle no larger than ${limits.osm.max_rectangle_area_km2.toLocaleString()} km², or select a named place boundary.`)
    if (workflow === 'osm' && boundary && selectedArea > limits.osm.max_boundary_area_km2) return setError(`Select a named place boundary no larger than ${limits.osm.max_boundary_area_km2.toLocaleString()} km².`)
    if (workflow === 'naip' && imagerySource === 'naip' && naipBlocked) return setError(naipBlocked)
    const run = async () => {
      setSubmitting(true)
      try {
        if (workflow === 'elevation') {
          terrain.setJob(await api.createElevationJob(bounds, previewSize, label || 'Selected area', elevationSource, noaaDem?.id))
        } else if (workflow === 'naip') {
          imagery.setJob(await api.createNAIPJob(
            bounds,
            label || 'Selected area',
            naipSelectionMode,
            naipYear,
            naipBands,
            imagerySource,
            noaaImagery?.id,
            internationalSource ? internationalSelection?.id : undefined,
            imageryFilters,
          ))
        } else {
          vectors.setJob(await api.createOSMJob(
            bounds,
            label || 'Selected area',
            featureType,
            featureSubtype,
            boundary,
            outputFormat,
            targetExportId || null,
          ))
        }
      } catch (reason) {
        setBatch(null)
        setError(reason instanceof Error ? reason.message : 'Could not start the extraction')
      } finally { setSubmitting(false) }
    }
    if (enqueue) {
      setQueue(items => [...items, { title: (label || 'Selected area') + ' · ' + (workflow === 'osm' ? featureType : workflow === 'naip' ? imageryNames[imagerySource] : elevationSource), workflow, run }])
    } else await run()
  }

  const updateEdge = (edge: keyof BoundingBox, value: string) => {
    const number = Number(value)
    if (Number.isFinite(number)) {
      setBoundary(null)
      setBoundaryArea(null)
      setBounds((current) => ({ ...current, [edge]: number }))
    }
  }

  const clearBoundary = () => {
    setBoundary(null)
    setBoundaryArea(null)
  }

  const clearRequestCache = async () => {
    setStorageBusy(true)
    setStorageMessage('')
    try {
      const result = await api.clearCache()
      setStorage(result.storage)
      setStorageMessage(`${formatBytes(result.removed.bytes)} of reusable cache removed.`)
    } catch (reason) {
      setStorageMessage(reason instanceof Error ? reason.message : 'Could not clear the cache.')
    } finally {
      setStorageBusy(false)
    }
  }

  const removeDataset = async (item: DatasetResult) => {
    if (!window.confirm(`Permanently delete the saved terrain files for “${item.label}”?`)) return
    setStorageBusy(true)
    setStorageMessage('')
    try {
      await api.deleteDataset(item.id)
      const remaining = recent.filter((dataset) => dataset.id !== item.id)
      setRecent(remaining)
      if (active.id === item.id) setActive(remaining[0] || demoDataset)
      setStorage(await api.storage())
      setLibraryOffset(n => Math.max(0, n - 1))
      setStorageMessage(`Deleted ${item.label}.`)
    } catch (reason) {
      setStorageMessage(reason instanceof Error ? reason.message : 'Could not delete the terrain dataset.')
    } finally {
      setStorageBusy(false)
    }
  }

  const removeNAIPImagery = async (item: NAIPImageryResult) => {
    if (!window.confirm(`Permanently delete the saved imagery for “${item.label}”?`)) return
    setStorageBusy(true)
    setStorageMessage('')
    try {
      const result = await api.deleteNAIPImagery(item.id)
      const remaining = recentNAIP.filter((imagery) => imagery.id !== item.id)
      setRecentNAIP(remaining)
      if (activeNAIP?.id === item.id) setActiveNAIP(remaining[0] || null)
      setStorage(await api.storage())
      setLibraryOffset(n => Math.max(0, n - 1))
      setStorageMessage(`${result.message}.`)
    } catch (reason) {
      setStorageMessage(reason instanceof Error ? reason.message : 'Could not delete the imagery.')
    } finally {
      setStorageBusy(false)
    }
  }
  const removeOSMExport = async (item: OSMExportResult) => {
    if (!window.confirm(`Permanently delete the OSM dataset and ZIP for “${item.label}”?`)) return
    setStorageBusy(true)
    setStorageMessage('')
    try {
      const result = await api.deleteOSMExport(item.id)
      const remaining = recentOSM.filter((osmExport) => osmExport.id !== item.id)
      setRecentOSM(remaining)
      if (activeOSM?.id === item.id) setActiveOSM(remaining[0] || null)
      if (targetExportId === item.id) setTargetExportId('')
      setStorage(await api.storage())
      setLibraryOffset(n => Math.max(0, n - 1))
      setStorageMessage(`${result.message}.`)
    } catch (reason) {
      setStorageMessage(reason instanceof Error ? reason.message : 'Could not delete the OSM export.')
    } finally {
      setStorageBusy(false)
    }
  }

  const [libraryOffset, setLibraryOffset] = useState(20)
  const [hasMore, setHasMore] = useState(true)
  const loadOlder = async () => {
    setStorageBusy(true)
    try {
      const [dems, images, exports] = await Promise.all([
        api.datasets(libraryOffset), api.naipImagery(libraryOffset), api.osmExports(libraryOffset),
      ])
      setRecent(prev => [...prev, ...dems.filter(d => !prev.some(i => i.id === d.id))])
      setRecentNAIP(prev => [...prev, ...images.filter(d => !prev.some(i => i.id === d.id))])
      setRecentOSM(prev => [...prev, ...exports.filter(d => !prev.some(i => i.id === d.id))])
      setHasMore(Math.max(dems.length, images.length, exports.length) === 20)
      setLibraryOffset(v => v + 20)
    } catch { setStorageMessage('Could not load older records.') }
    finally { setStorageBusy(false) }
  }

  const reopen = (item: DatasetResult | NAIPImageryResult | OSMExportResult) => {
    if ('feature_classes' in item) {
      switchWorkflow('osm')
      setActiveOSM(item)
      setOutputFormat(osmOutputFormatFor(item))
      setFeatureType(item.feature_type)
      setFeatureSubtype(item.feature_subtype || '')
    } else if ('bands' in item) {
      switchWorkflow('naip')
      setActiveNAIP(item)
      setImagerySource(item.source || 'naip')
      setNAIPBands(item.bands)
    } else {
      switchWorkflow('elevation')
      setActive(item)
      setElevationSource(item.provenance?.requested_source === 'noaa' ? 'noaa' : 'usgs_seamless')
    }
    setBounds(item.bounds)
    clearBoundary()
    setQuery('')
    setLabel(item.label)
    setTargetExportId('')
    setStorageOpen(false)
  }

  const stats = active.preview.statistics
  const busy = submitting || current.busy || !!batch
  const availableSubtypes = subtypeOptions[featureType] || []
  const targetOSM = recentOSM.find((item) => item.id === targetExportId)
  const activeOSMFormat = activeOSM ? osmOutputFormatFor(activeOSM) : outputFormat

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-mark">
          <img src="/geospatial-extraction-studio-logo-green.png" alt="" aria-hidden="true" />
        </div>
        <div className="brand-copy"><strong>Geospatial Extraction Studio</strong><span>Local geospatial workflows</span></div>
        <div className="topbar-rule" />
        <div className={`service-status ${backendOnline ? 'online' : ''}`}><span className="status-dot" />{backendOnline ? 'Local service ready' : 'Start local service'}</div>
        <a className="legal-chip" href="/api/legal/third-party-notices" target="_blank" rel="noreferrer"><FileText size={14} /> Legal notices</a>
        <button className="storage-chip" onClick={() => setStorageOpen(true)}><HardDrive size={14} /> Library · {storage ? formatBytes(storage.total_bytes) : '—'}</button>
        <div className="source-chip"><Database size={14} /> {workflow === 'elevation' ? active.provider : workflow === 'naip' ? activeNAIP?.provider || imageryNames[imagerySource] : 'OpenStreetMap'}</div>
      </header>

      {storageOpen && <div className="storage-backdrop" onClick={() => setStorageOpen(false)}>
        <section className="storage-panel" role="dialog" aria-modal="true" aria-label="Geospatial Extraction Studio storage" onClick={(event) => event.stopPropagation()}>
          <div className="storage-header"><div><span>Local storage</span><strong>Dataset library</strong></div><button aria-label="Close storage" onClick={() => setStorageOpen(false)}><X size={18} /></button></div>
          <div className="storage-totals">
            <div><span>Reusable cache</span><strong>{formatBytes(storage?.cache.bytes || 0)}</strong></div>
            <div><span>Terrain files</span><strong>{formatBytes(storage?.terrain.bytes || 0)}</strong></div>
            <div><span>Imagery</span><strong>{formatBytes(storage?.imagery.bytes || 0)}</strong></div>
            <div><span>OSM exports</span><strong>{formatBytes(storage?.osm_exports.bytes || 0)}</strong></div>
          </div>
          <SavedReview key={recent.length + ':' + recentNAIP.length + ':' + recentOSM.length} />
          <div className="storage-cache-row"><div><strong>Request cache</strong><span>Safe to clear. Completed terrain, imagery, and OSM datasets are preserved.</span></div><button disabled={storageBusy || !storage?.cache.bytes} onClick={clearRequestCache}><Trash2 size={14} /> Clear cache</button></div>
          <div className="storage-list"><div className="storage-list-title"><span>Saved imagery</span><b>{recentNAIP.length}</b></div>
            {recentNAIP.length ? recentNAIP.map((item) => <div className="storage-item" key={item.id}><div><strong>{item.label}</strong><span>{item.years.join(' / ')} · {item.spatial.resolution_m == null ? 'Spacing in CRS units' : `${item.spatial.resolution_m} m`} · {item.spatial.band_count} bands</span></div><button className="library-open" onClick={() => reopen(item)}>Open</button><button disabled={storageBusy} aria-label={`Delete ${item.label} imagery`} onClick={() => removeNAIPImagery(item)}><Trash2 size={14} /></button></div>) : <p className="storage-empty">No saved imagery.</p>}
          </div>          <div className="storage-list"><div className="storage-list-title"><span>Saved OSM datasets</span><b>{recentOSM.length}</b></div>
            {recentOSM.length ? recentOSM.map((item) => <div className="storage-item" key={item.id}><div><strong>{item.label}</strong><span>{osmOutputFormatLabels[osmOutputFormatFor(item)]} · {item.feature_classes.length} layer{item.feature_classes.length === 1 ? '' : 's'} · {item.feature_count.toLocaleString()} features</span></div><button className="library-open" onClick={() => reopen(item)}>Open</button><button disabled={storageBusy} aria-label={`Delete ${item.label} OSM export`} onClick={() => removeOSMExport(item)}><Trash2 size={14} /></button></div>) : <p className="storage-empty">No saved OSM datasets.</p>}
          </div>
          <div className="storage-list"><div className="storage-list-title"><span>Saved terrain datasets</span><b>{recent.length}</b></div>
            {recent.length ? recent.map((item) => <div className="storage-item" key={item.id}><div><strong>{item.label}</strong><span>{item.product}</span></div><button className="library-open" onClick={() => reopen(item)}>Open</button><button disabled={storageBusy} aria-label={`Delete ${item.label} terrain dataset`} onClick={() => removeDataset(item)}><Trash2 size={14} /></button></div>) : <p className="storage-empty">No saved terrain datasets.</p>}
          </div>
          {hasMore && Math.max(recent.length, recentNAIP.length, recentOSM.length) >= libraryOffset && <button className="tool" disabled={storageBusy} onClick={loadOlder}>Load older datasets</button>}
          {storageMessage && <p className="storage-message">{storageMessage}</p>}
        </section>
      </div>}

      <main className="workspace">
        <aside className="control-panel">
          <div className="control-panel-scroll">
          <div className="workflow-tabs" role="tablist" aria-label="Extraction workflow">
            <button className={workflow === 'elevation' ? 'active' : ''} onClick={() => switchWorkflow('elevation')}><Mountain size={15} />Elevation</button>
            <button className={workflow === 'naip' ? 'active' : ''} onClick={() => switchWorkflow('naip')}><Images size={15} />Imagery</button>
            <button className={workflow === 'osm' ? 'active' : ''} onClick={() => switchWorkflow('osm')}><Archive size={15} />OSM features</button>
          </div>
          <ProjectTools snapshot={{
            label: label.trim() || 'Selected area', bounds, boundary, boundary_source: boundary ? boundarySource : 'unknown', workflow, preview_size: previewSize,
            elevation_source: elevationSource, imagery_source: imagerySource,
            feature_type: featureType, feature_subtype: featureSubtype, output_format: outputFormat,
            terrain_id: active.id === 'demo' ? undefined : active.id, imagery_id: activeNAIP?.id, osm_id: activeOSM?.id,
          }} open={openProject} />
          {workflow === 'elevation' && active.id !== 'demo' && <>
            <LayerTools key={active.id} dem={active} imagery={recentNAIP} vectors={recentOSM} onChange={setOverlay} />
            <ExportTools key={'dem' + active.id} item={active} kind="terrain" boundarySource={boundarySource} boundary={boundary} />
          </>}
          {workflow === 'naip' && activeNAIP && <ExportTools key={activeNAIP.id} item={activeNAIP} kind="imagery" boundarySource={boundarySource} boundary={boundary} />}
          {workflow === 'naip' && imagerySource === 'naip' && <div className={'provider-state' + (naipAvailabilityError || naipBlocked ? ' warn' : '')} role="status">
            {naipAvailabilityLoading ? 'Checking NAIP…' : naipAvailabilityError ? 'NAIP unavailable for this area' : naipBlocked ? 'NAIP · coverage only. Review license details below.' : naipAvailability ? 'NAIP · coverage available' : 'Waiting for NAIP'}
            {!naipAvailabilityLoading && (naipAvailabilityError || naipBlocked) && <button className="tool" onClick={() => setNAIPCheck(n => n + 1)}>Recheck</button>}
          </div>}
          {(usingNOAA || (workflow === 'naip' && internationalSource)) && <p className="provider-state" role="status">{usingNOAA ? 'NOAA' : imageryNames[imagerySource]} · {catalogStatus}</p>}
          <div className="eyebrow"><Sparkles size={14} /> New {workflow === 'elevation' ? 'terrain' : workflow === 'naip' ? 'imagery' : 'feature'} extract</div>
          <h1>{workflow === 'elevation' ? <>Turn a place into<br />a terrain surface.</> : workflow === 'naip' ? <>Download imagery<br />for your study area.</> : <>Turn an area into<br />GIS feature classes.</>}</h1>
          <p className="lede">{workflow === 'elevation' ? 'Search a U.S. location or draw a rectangle. The source GeoTIFF is preserved and a lightweight elevation preview is built.' : workflow === 'naip' ? 'Choose a source and location: U.S. aerial surveys, LINZ in New Zealand, SWISSIMAGE in Switzerland, or Sentinel-2 satellite imagery worldwide.' : 'Search anywhere or draw a rectangle, choose an OSM tag and output format, and receive a zipped GIS dataset with its required attribution notice.'}</p>

          <section className="panel-section search-section">
            <div className="section-label"><span>01</span> Find a location <em>{worldwideSearch ? 'Worldwide' : 'U.S.'}</em></div>
            <form className="search-box" onSubmit={searchPlaces}>
              <Search size={17} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={worldwideSearch ? 'City, landmark, or address worldwide' : 'U.S. city, landmark, or address'} />
              <button type="submit" aria-label="Search">{searching ? <Activity className="spin" size={16} /> : <span>Go</span>}</button>
            </form>
            {places.length > 0 && <div className="search-results">{places.map((place) => <button key={`${place.latitude}-${place.longitude}`} onClick={() => selectPlace(place)}><MapPin size={15} /><span>{place.name}</span></button>)}</div>}
          </section>

          <section className="panel-section">
            <div className="section-label"><span>02</span> Define the area <em>{workflow === 'osm' && boundary ? 'Named place boundary' : 'Draw on map'}</em></div>
            <div className="coordinate-grid">{(['west', 'north', 'east', 'south'] as Array<keyof BoundingBox>).map((edge) => <label key={edge}><span>{edge}</span><input type="number" step="0.000001" value={bounds[edge]} onChange={(event) => updateEdge(edge, event.target.value)} /></label>)}</div>
            <div className="area-readout"><Map size={15} /><span>{workflow === 'osm' && boundary ? 'Boundary footprint' : 'Selected footprint'}</span><strong>{selectedArea.toFixed(1)} km²</strong></div>
          </section>

          <section className="panel-section">
            <div className="section-label"><span>03</span> Extraction settings</div>
            {workflow === 'osm' && (
              <>
              <label className="field-label">Output format
                <div className="select-wrap"><select value={outputFormat} disabled={Boolean(targetOSM)} onChange={(event) => setOutputFormat(event.target.value as OSMOutputFormat)}>
                  <option value="openfilegdb">OpenFileGDB (.gdb)</option>
                  <option value="geopackage">GeoPackage (.gpkg)</option>
                </select><ChevronDown size={16} /></div>
              </label>
              <label className="field-label">Output dataset
                <div className="select-wrap"><select value={targetExportId} onChange={(event) => selectTargetExport(event.target.value)}>
                  <option value="">Create a new {osmOutputFormatLabels[outputFormat]} dataset</option>
                  {recentOSM.map((item) => <option key={item.id} value={item.id}>Add to {item.label} · {osmOutputFormatLabels[osmOutputFormatFor(item)]} · {item.feature_classes.length} layer{item.feature_classes.length === 1 ? '' : 's'}</option>)}
                </select><ChevronDown size={16} /></div>
              </label>
              </>
            )}
            <label className="field-label">Dataset label<input value={label} disabled={workflow === 'osm' && Boolean(targetOSM)} onChange={(event) => setLabel(event.target.value)} /></label>
            {workflow === 'elevation' ? (
              <>
                <label className="field-label">Elevation source<div className="select-wrap"><select value={elevationSource} onChange={(event) => setElevationSource(event.target.value as ElevationSource)}><option value="usgs_seamless">USGS 3DEP · seamless</option><option value="noaa">NOAA Digital Coast · survey DEMs</option></select><ChevronDown size={16} /></div></label>
                {elevationSource === 'noaa' && <NOAAOptions onStatus={setCatalogStatus} bounds={bounds} kind="dem" selected={noaaDem} onSelect={setNOAADem} />}
                <label className="field-label">Terrain preview detail<div className="select-wrap"><select value={previewSize} onChange={(event) => setPreviewSize(Number(event.target.value))}><option value={64}>Compact · 64 × 64</option><option value={96}>Balanced · 96 × 96</option><option value={128}>Detailed · 128 × 128</option></select><ChevronDown size={16} /></div><span className="field-hint">{elevationSource === 'noaa' ? 'NOAA extracts use the selected survey’s raster spacing. This setting only controls viewer performance.' : 'The downloadable source uses an adaptive ~10 m grid; this setting only controls viewer performance.'}</span></label>
              </>
            ) : workflow === 'naip' ? (
              <>
                <label className="field-label">Imagery source<div className="select-wrap"><select aria-label="Imagery source" value={imagerySource} onChange={(event) => { setImagerySource(event.target.value as ImagerySource); setInternationalSelection(null); setPlaces([]) }}><option value="naip">USDA NAIP · United States</option><option value="noaa">NOAA Digital Coast · aerial surveys</option><option value="linz">LINZ · New Zealand imagery</option><option value="swissimage">SWISSIMAGE · Switzerland imagery</option><option value="sentinel2">Sentinel-2 · worldwide satellite imagery</option></select><ChevronDown size={16} /></div><span className="field-hint">Availability is checked automatically for the current rectangle.</span></label>
                {internationalSource ? <InternationalImageryOptions onStatus={setCatalogStatus} bounds={bounds} source={internationalSource} filters={imageryFilters} onFiltersChange={setImageryFilters} selected={internationalSelection} onSelect={setInternationalSelection} /> : imagerySource === 'noaa' ? <NOAAOptions onStatus={setCatalogStatus} bounds={bounds} kind="imagery" selected={noaaImagery} onSelect={setNOAAImagery} /> : <>
                <label className="field-label">Imagery date
                  <div className="select-wrap"><select value={naipSelectionMode === 'year' ? `year:${naipYear || ''}` : naipSelectionMode} disabled={naipAvailabilityLoading || !naipAvailability} onChange={(event) => {
                    const value = event.target.value
                    if (value.startsWith('year:')) {
                      setNAIPSelectionMode('year')
                      setNAIPYear(Number(value.slice(5)))
                    } else {
                      setNAIPSelectionMode(value as NAIPSelectionMode)
                    }
                  }}>
                    <option value="latest_complete" disabled={!naipAvailability?.latest_complete_year}>Latest complete coverage{naipAvailability?.latest_complete_year ? ` · ${naipAvailability.latest_complete_year}` : ''}</option>
                    <option value="latest_per_tile">Newest imagery per tile{naipAvailability?.latest_per_tile_years.length ? ` · ${naipAvailability.latest_per_tile_years.join(' / ')}` : ''}</option>
                    {naipAvailability?.years.filter((item) => item.fully_covered).map((item) => <option key={item.year} value={`year:${item.year}`}>{item.year} complete coverage · {item.gsd_m} m</option>)}
                  </select><ChevronDown size={16} /></div>
                  <span className="field-hint">Complete coverage uses one consistent year. Per-tile mode may contain visible date seams.</span>
                </label>
                </>}
                {!internationalSource && <label className="field-label">Bands<div className="select-wrap"><select value={naipBands} onChange={(event) => setNAIPBands(event.target.value as NAIPBands)}><option value="rgb">Natural color · RGB</option><option value="rgbnir">Four band · RGB + near infrared</option></select><ChevronDown size={16} /></div></label>}
                {imagerySource === 'naip' && <div className={`naip-availability ${naipSizeTooLarge || naipAvailabilityError ? 'error' : ''}`}>
                  {naipAvailabilityLoading ? <><Activity className="spin" size={14} /><span>Checking published NAIP coverage…</span></>
                    : naipAvailabilityError ? <span>{naipAvailabilityError}</span>
                    : naipNeedsYear ? <span>No single year covers the area. Select “Newest imagery per tile” to combine years.</span>
                    : naipAvailability ? <>
                      <span>{selectedNAIPYear?.coverage_percent ?? naipAvailability.latest_per_tile_coverage_percent}% coverage · {selectedNAIPYear?.gsd_m ?? naipAvailability.latest_per_tile_gsd_m} m</span>
                      <strong>{naipEstimatedPixels.toLocaleString()} pixels estimated</strong>
                      {naipLicense && <ReuseNotice review={naipLicense} />}
                      {naipSizeTooLarge && <small>Draw a smaller rectangle to stay below {naipAvailability.max_output_pixels.toLocaleString()} pixels.</small>}
                    </> : <span>Define an area to check coverage.</span>}
                </div>}
              </>
            ) : (
              <>
                <label className="field-label">OSM feature type<div className="select-wrap"><select value={featureType} onChange={(event) => { setFeatureType(event.target.value); setFeatureSubtype('') }}>{featureTypes.map((item) => <option key={item} value={item}>{item}</option>)}</select><ChevronDown size={16} /></div></label>
                <label className="field-label">Subtype / tag value <em>Optional</em><input list="osm-subtypes" value={featureSubtype} onChange={(event) => setFeatureSubtype(event.target.value)} placeholder="All values" /><datalist id="osm-subtypes">{availableSubtypes.map((item) => <option key={item} value={item} />)}</datalist></label>
              </>
            )}
          </section>

            {workflow === 'elevation' && !usingNOAA && <div className="reuse-notice">
              <b>USGS National Map · Public domain</b>
              <span>USGS requests credit for 3DEP data. Check product-specific exceptions.</span>
              <a href="https://www.usgs.gov/faqs/what-are-terms-uselicensing-map-services-and-data-national-map" target="_blank" rel="noreferrer">USGS terms ↗</a>
            </div>}
            {workflow === 'osm' && <div className="reuse-notice">
              <b>© OpenStreetMap contributors · ODbL 1.0</b>
              <span>Retain attribution. Public use of a derivative database can require sharing it under the same license.</span>
              <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap terms ↗</a>
            </div>}
            <details className="studio-tools">
              <summary>Batch queue · {queue.length} waiting</summary>
              <p>Queue the current settings, then change areas or sources. Keep this window open. A failed or cancelled job pauses the queue.</p>
              <button className="tool" disabled={!limits || !!batch || selectionUnavailable} onClick={() => extract(true)}>Add current extraction</button>
              {queue.map((task, i) => <div className="tool-row" key={i}>{task.title}<button className="tool" aria-label={'Remove ' + task.title} onClick={() => setQueue(queue.filter((_, j) => i !== j))}>×</button></div>)}
              {batch ? <button className="tool" onClick={() => setBatch(null)}>Pause after this job</button> :
                <button className="tool" disabled={!queue.length || busy || vectors.busy || imagery.busy || terrain.busy} onClick={startNext}>Run queue</button>}
            </details>
            {workflow !== 'osm' && <p className="source-note">{rasterBudget}</p>}
            {error && <div className="error-message">{error}</div>}
            {currentJob?.error && <div role="alert" className="error-message">{currentJob.error}</div>}
            <p className="source-note">{workflow === 'naip' && internationalSource ? `${imageryNames[imagerySource]} · source windows, GeoTIFF, masks, license declarations, and source evidence preserved` : usingNOAA ? 'NOAA Digital Coast · source windows, AOI raster, and source evidence preserved with declared metadata' : workflow === 'elevation' ? 'USGS 3DEP seamless source raster and lightweight preview are stored separately' : workflow === 'naip' ? 'NAIP imagery provided by USDA Farm Service Agency · AOI GeoTIFF and source-item manifest stored separately' : targetOSM ? `Adding to ${targetOSM.label} · Existing layers are preserved` : 'OpenStreetMap via Overpass · acceptable for modest, user-triggered local use only; not reliable or suitable for scaled or commercial deployment'}</p>
          </div>
          <div className="extract-actions">
            {currentJob && <div className="job-progress" role="status"><div><span>{currentJob.message}</span><strong>{currentJob.progress}%</strong></div><div className="progress-track"><i style={{ width: `${currentJob.progress}%` }} /></div></div>}
            {current.warning && <div className="error-message settings-error">{current.warning}<button onClick={current.retry}>Reconnect</button></div>}
            {limitsError && <div className="error-message settings-error" role="alert"><span>{limitsError}</span><button onClick={() => setLimitsAttempt((attempt) => attempt + 1)}>Retry connection</button></div>}
            {current.busy ? <button className="extract-button cancel-job" disabled={current.stopping || currentJob?.committing || currentJob?.cancel_requested} onClick={current.cancel}>{currentJob?.committing ? 'Finishing…' : current.stopping || currentJob?.cancel_requested ? 'Stopping…' : 'Cancel extraction'}</button> : <button className="extract-button" disabled={busy || !backendOnline || !limits || selectionUnavailable} onClick={() => extract()}>{currentJob?.state === 'failed' && 'Retry · '}{workflow === 'elevation' ? <Box size={18} /> : workflow === 'naip' ? <Images size={18} /> : <Archive size={18} />}{busy ? 'Working…' : workflow === 'elevation' ? 'Extract elevation' : workflow === 'naip' ? 'Extract imagery' : targetOSM ? 'Add feature classes' : `Build ${osmOutputFormatLabels[outputFormat]}`}</button>}
          </div>
        </aside>

        <section className={`canvas-workspace ${expanded ? 'expanded' : ''}`} style={{ '--map-width': split + '%' } as React.CSSProperties}>
          <div className="map-pane pane">
            <div className="pane-header"><div><span className="pane-kicker">Shared selection</span><strong>Area of interest</strong></div><div className="pane-badge"><MapPin size={14} /> {selectedArea.toFixed(1)} km²</div><button className="tool" aria-label={expanded ? 'Restore split view' : 'Expand map'} title={expanded ? 'Restore · Esc' : 'Expand map'} onClick={() => setExpanded(!expanded)}>{expanded ? 'Restore' : 'Expand'}</button></div>
            <MapSelector
              bounds={bounds}
              boundary={workflow === 'osm' ? boundary : null}
              featureData={workflow === 'osm' ? osmPreview : null}
              featureDataLoading={workflow === 'osm' && osmPreviewLoading}
              featureDataError={workflow === 'osm' ? osmPreviewError : ''}
              onBoundsChange={setBounds}
              onBoundaryClear={clearBoundary}
            />
          </div>

          <div className="split-grip" role="separator" aria-label="Resize map" aria-orientation="vertical" tabIndex={0} aria-valuemin={26} aria-valuemax={72} aria-valuenow={split}
            onPointerDown={e => e.currentTarget.setPointerCapture(e.pointerId)}
            onPointerMove={e => {
              if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
              const r = e.currentTarget.parentElement!.getBoundingClientRect()
              setSplit(Math.max(26, Math.min(72, Math.round(100 * (e.clientX - r.left - 12) / (r.width - 24)))))
            }}
            onKeyDown={e => {
              if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') setSplit(v => Math.min(72, Math.max(26, v + (e.key === 'ArrowLeft' ? -3 : 3))))
            }} onDoubleClick={() => setSplit(39)} />
          {workflow === 'elevation' ? (
            <div className="terrain-pane pane">
              <div className="pane-header terrain-header"><div><span className="pane-kicker">{!has3D ? '2D · WebGL unavailable' : flat ? '2D relief' : '3D surface'}</span><strong>{active.label}</strong></div><div className="viewer-controls">{has3D && <button onClick={() => setFlat(!flat)}>{flat ? '3D' : '2D'}</button>}{has3D && !flat && <><label className="exaggeration-control" title="ArcGIS-style vertical exaggeration: 0× is flat and 1× is real scale"><SlidersHorizontal size={14} /><input className="exaggeration-slider" aria-label="Vertical exaggeration slider" type="range" min="0" max="4" step="0.1" value={exaggeration} onChange={(event) => setExaggeration(Number(event.target.value))} /><input className="exaggeration-value" aria-label="Vertical exaggeration value" title="Enter a value from 0 to 4" type="number" min="0" max="4" step="0.1" value={exaggeration} onChange={(event) => setExaggeration(Math.min(4, Math.max(0, Number(event.target.value) || 0)))} /><b>×</b></label><button className={wireframe ? 'active' : ''} onClick={() => setWireframe((value) => !value)}>Mesh</button><button className={showSeaLevel ? 'active' : ''} aria-pressed={showSeaLevel} title="Show the 0 m sea-level reference" onClick={() => setShowSeaLevel((value) => !value)}>Sea level</button></>}<div className="select-wrap compact"><select value={colorRamp} onChange={(event) => setColorRamp(event.target.value as ColorRamp)}><option value="topographic">Topo</option><option value="ember">Ember</option><option value="glacial">Glacial</option></select><ChevronDown size={13} /></div></div></div>
              <TerrainViewer flat={!has3D || flat} overlay={overlay?.url} onUnavailable={noGL} preview={active.preview} bounds={active.bounds} exaggeration={exaggeration} wireframe={wireframe} colorRamp={colorRamp} showSeaLevel={showSeaLevel} />
              {overlay && <div className="overlay-credit">{overlay.imagery && <span>{overlay.imagery}</span>}{overlay.osm && <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap contributors · ODbL</a>}</div>}
              <div className="terrain-stats"><Stat label="Low" value={stats.minimum.toLocaleString()} suffix=" m" /><Stat label="Mean" value={stats.mean.toLocaleString()} suffix=" m" /><Stat label="High" value={stats.maximum.toLocaleString()} suffix=" m" /><Stat label="Relief" value={stats.relief.toLocaleString()} suffix=" m" /></div>
              {active.id !== 'demo' && <div className="package-actions"><a className="download-button" href={active.files.package_download || `/api/datasets/${active.id}/download/package`}><Download size={15} /> Download DEM + sources</a>{active.files.documentation_download && <a className="manifest-download" href={active.files.documentation_download}><FileText size={15} /> Source documentation</a>}</div>}
            </div>
          ) : workflow === 'naip' ? (
            <div className="naip-pane pane">
              <div className="pane-header"><div><span className="pane-kicker">{activeNAIP?.source === 'sentinel2' ? 'Satellite imagery' : 'Imagery'}</span><strong>{activeNAIP?.label || 'Ready for an imagery extraction'}</strong></div>{activeNAIP && <div className="pane-badge"><Images size={14} /> {activeNAIP.years.join(' / ')}</div>}</div>
              {activeNAIP ? <>
                <div className="naip-preview"><img src={activeNAIP.files.preview_download} alt={`Imagery preview for ${activeNAIP.label}`} /></div>
                <div className="naip-preview-footer"><div><span>{activeNAIP.date_precision === 'year' ? `Acquisition year: ${activeNAIP.years.join(' / ')}` : <>{activeNAIP.acquisition_start?.slice(0, 10)}{activeNAIP.acquisition_end && activeNAIP.acquisition_end !== activeNAIP.acquisition_start ? ` – ${activeNAIP.acquisition_end.slice(0, 10)}` : ''}</>}</span><strong>{activeNAIP.spatial.width.toLocaleString()} × {activeNAIP.spatial.height.toLocaleString()} · {activeNAIP.spatial.band_count} bands</strong>{activeNAIP.source === 'sentinel2' && <small className="naip-credit">Cloud mask: {activeNAIP.cloud_mask === false ? 'Off · clouds and shadows retained' : 'On · clouds and shadows transparent'}</small>}<small className="naip-credit">{activeNAIP.attribution || 'NAIP imagery provided by USDA Farm Service Agency'}</small><small className="naip-credit">License record: {activeNAIP.source_license_summary || 'Not declared; verify before redistribution'}</small></div><a className="manifest-download" href={activeNAIP.files.manifest_download}><FileText size={15} /> Source manifest</a></div>
              </> : <div className="naip-empty"><span><Images size={34} /></span><h2>Select imagery for this location</h2><p>{internationalSource ? 'Choose a survey, acquisition year, or satellite date for the selected rectangle. Gaps remain transparent.' : usingNOAA ? 'Choose a NOAA survey for the selected rectangle. Coverage gaps remain NoData.' : naipAvailabilityLoading ? 'Checking published NAIP acquisitions…' : naipAvailability ? `${naipAvailability.years.length} acquisition year${naipAvailability.years.length === 1 ? '' : 's'} found. Latest complete coverage: ${naipAvailability.latest_complete_year || 'not available'}.` : 'Draw a rectangle or search for a U.S. location to check coverage.'}</p></div>}
                {activeNAIP && <div className="package-actions"><a className="download-button" href={activeNAIP.files.package_download || `/api/naip/imagery/${activeNAIP.id}/download/package`}><Download size={15} /> Download imagery + sources</a>{activeNAIP.files.documentation_download && <a className="manifest-download" href={activeNAIP.files.documentation_download}><FileText size={15} /> Source documentation</a>}</div>}
            </div>
          ) : (
            <div className="osm-pane pane">
              <div className="pane-header"><div><span className="pane-kicker">{osmOutputFormatLabels[activeOSMFormat]} export</span><strong>{activeOSM?.label || 'Ready for an OSM extraction'}</strong></div>{activeOSM && <div className="pane-badge"><Archive size={14} /> {activeOSM.feature_count.toLocaleString()} features</div>}</div>
              <div className="osm-summary">
                <div className="osm-hero"><span><Archive size={30} /></span><h2>{activeOSM ? 'OSM dataset ready' : 'Use the shared map to define your extract'}</h2><p>{activeOSM ? `${activeOSM.feature_classes.length} feature class${activeOSM.feature_classes.length === 1 ? '' : 'es'} created from ${activeOSM.feature_type}${activeOSM.feature_subtype ? `=${activeOSM.feature_subtype}` : ''}.` : 'Choose a feature type and optional tag value. Geospatial Extraction Studio splits mixed geometries into GIS-ready feature classes.'}</p></div>
                {activeOSM && <><div className="osm-metrics"><Stat label="Features" value={activeOSM.feature_count.toLocaleString()} /><Stat label="Classes" value={activeOSM.feature_classes.length} /><Stat label="Area" value={activeOSM.area_km2.toLocaleString()} suffix=" km²" /></div><div className="class-list"><span>Feature classes</span>{activeOSM.feature_classes.map((item) => <code key={item}>{item}</code>)}</div><a className="osm-download" href={activeOSM.files.download}><Download size={17} /> Download {osmOutputFormatLabels[activeOSMFormat]} + attribution</a></>}
                <p className="license-note">© OpenStreetMap contributors · Open Data Commons Open Database License (ODbL) 1.0</p><p className="service-use-notice">Public OSM services are acceptable for modest, user-triggered local use. They are not reliable or suitable for scaled or commercial deployment; use a contracted or self-hosted provider first.</p>
              </div>
            </div>
          )}

          {workflow === 'elevation' ? (
            <div className="data-strip"><div className="dataset-summary"><span className="summary-icon"><Database size={18} /></span><div><span>{active.provider}</span><strong>{active.product}</strong></div></div><div className="metadata-pills"><span>CRS <b>{active.preview.spatial.crs}</b></span><span>Source grid <b>{active.preview.spatial.source_width} × {active.preview.spatial.source_height}</b></span><span>Preview <b>{active.preview.grid.columns} × {active.preview.grid.rows}</b></span><span>Vertical datum <b>{active.preview.spatial.vertical_datum}</b></span></div></div>
          ) : workflow === 'naip' ? (
            activeNAIP ? <div className="data-strip"><div className="dataset-summary"><span className="summary-icon"><Images size={18} /></span><div><span>{activeNAIP.provider}</span><strong>{activeNAIP.product}</strong></div></div><div className="metadata-pills"><span>Years <b>{activeNAIP.years.join(' / ') || 'Not declared'}</b></span><span>Resolution <b>{activeNAIP.spatial.resolution_m == null ? 'See CRS units' : `${activeNAIP.spatial.resolution_m} m`}</b></span><span>CRS <b>{activeNAIP.spatial.crs}</b></span><span>Coverage <b>{activeNAIP.coverage_percent}%</b></span></div><a className="download-button" href={activeNAIP.files.package_download || `/api/naip/imagery/${activeNAIP.id}/download/package`}><Download size={15} /> Imagery + sources</a></div> : <div className="data-strip empty-strip">Imagery details will appear here.</div>
          ) : activeOSM ? (
            <div className="data-strip"><div className="dataset-summary"><span className="summary-icon"><Archive size={18} /></span><div><span>{activeOSM.provider}</span><strong>{activeOSM.feature_type}{activeOSM.feature_subtype ? `=${activeOSM.feature_subtype}` : ''}</strong></div></div><div className="metadata-pills"><span>Format <b>{osmOutputFormatLabels[activeOSMFormat]}</b></span><span>License <b>ODbL 1.0</b></span><span>Archive <b>ZIP</b></span></div><a className="download-button" href={activeOSM.files.download}><Download size={15} /> Download</a></div>
          ) : <div className="data-strip empty-strip">OSM export details will appear here.</div>}

          {workflow === 'elevation' && recent.length > 0 && <div className="recent-strip"><span>Recent terrain</span>{recent.slice(0, 3).map((item) => <button key={item.id} onClick={() => reopen(item)}><Database size={13} />{item.label}</button>)}</div>}
          {workflow === 'naip' && recentNAIP.length > 0 && <div className="recent-strip"><span>Recent imagery</span>{recentNAIP.slice(0, 3).map((item) => <button key={item.id} onClick={() => reopen(item)}><Images size={13} />{item.label}</button>)}</div>}
          {workflow === 'osm' && recentOSM.length > 0 && <div className="recent-strip"><span>Recent OSM</span>{recentOSM.slice(0, 3).map((item) => <button key={item.id} onClick={() => reopen(item)}><Archive size={13} />{item.label}</button>)}</div>}
        </section>
      </main>
    </div>
  )
}
