import { Component, lazy, Suspense, useEffect, useRef, useState } from 'react'
import type { ComponentProps, ReactNode } from 'react'
import type { TerrainScene } from './TerrainScene'

type Props = ComponentProps<typeof TerrainScene>
const Scene = lazy(() => import('./TerrainScene').then(m => ({ default: m.TerrainScene })))

export function supportsTerrain() {
  try {
    const gl = document.createElement('canvas').getContext('webgl2')
    gl?.getExtension('WEBGL_lose_context')?.loseContext()
    return !!gl
  } catch { return false }
}

class SceneBoundary extends Component<{ children: ReactNode; fail: () => void }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch() { this.props.fail() }
  render() { return this.state.failed ? null : this.props.children }
}

function Relief({ preview, colorRamp, overlay }: Props) {
  const ref = useRef<HTMLCanvasElement>(null)
  const [sample, setSample] = useState('')
  const { rows, columns, values, valid_mask } = preview.grid
  const { minimum, relief } = preview.statistics
  const dimensions = preview.spatial.dimensions_m
  useEffect(() => {
    const ctx = ref.current?.getContext('2d')
    if (!ctx) return
    setSample('')
    const palette = {
      topographic: ['#12434a','#397a69','#c2ad74','#905d42','#faf3d9'],
      ember: ['#241637','#842c58','#ce5e36','#efa046','#fff2c7'],
      glacial: ['#082942','#236483','#60bbbe','#bbd9e3','#ffffff'],
    }[colorRamp]
    const gradient = ctx.createLinearGradient(0, 0, 256, 0)
    palette.forEach((c, i) => gradient.addColorStop(i / 4, c))
    const scale = document.createElement('canvas')
    scale.width = 256
    const key = scale.getContext('2d')!
    key.fillStyle = gradient
    key.fillRect(0, 0, 256, 1)
    const colors = key.getImageData(0, 0, 256, 1).data
    const image = ctx.createImageData(columns, rows)
    values.forEach((line, y) => line.forEach((v, x) => {
      if (valid_mask && !valid_mask[y][x]) return
      const index = Math.max(0, Math.min(255, Math.round(255 * (v - minimum) / (relief || 1)))) * 4
      image.data.set(colors.subarray(index, index + 4), (y * columns + x) * 4)
    }))
    ctx.putImageData(image, 0, 0)
  }, [preview, colorRamp, columns, rows, values, valid_mask, minimum, relief])
  return <div className="terrain-canvas relief">
    <div className="relief-frame" style={{ aspectRatio: dimensions ? dimensions.join(' / ') : columns / rows,
      width: 'min(100cqw, ' + (100 * (dimensions ? dimensions[0] / dimensions[1] : columns / rows)) + 'cqh)' }}>
      <canvas ref={ref} width={columns} height={rows} aria-label="Elevation by color" onPointerMove={event => {
        const r = event.currentTarget.getBoundingClientRect()
        const x = Math.floor((event.clientX - r.left) * columns / r.width)
        const y = Math.floor((event.clientY - r.top) * rows / r.height)
        const v = values[y]?.[x]
        setSample(v === undefined || valid_mask?.[y]?.[x] === false ? 'NoData' : v.toLocaleString() + ' m')
      }} onPointerLeave={() => setSample('')} />
      {overlay && <img src={overlay} alt="" />}
    </div>
    <span className="relief-note">{sample || 'Move over the grid to sample elevation'}</span>
  </div>
}

export function TerrainViewer(props: Props & { flat: boolean }) {
  if (props.flat) return <Relief {...props} />
  return <SceneBoundary fail={props.onUnavailable}>
    <Suspense fallback={<Relief {...props} />}><Scene {...props} /></Suspense>
  </SceneBoundary>
}
