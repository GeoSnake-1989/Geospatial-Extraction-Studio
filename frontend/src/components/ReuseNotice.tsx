import type { ReuseReview } from '../types'

export function ReuseNotice({ review, pendingTiles = false }: { review: ReuseReview; pendingTiles?: boolean }) {
  if (review.export_blocked) return <div className="reuse-notice blocked" role="alert">{review.export_blocked}</div>
  if (review.export_blocked !== null) return <div className="reuse-notice" role="status">Checking reuse terms…</div>
  return <div className="reuse-notice" role="status">
    <b>{review.agency_guidance ? 'USDA NAIP · Contiguous U.S. imagery' : review.source_license_summary}</b>
    {review.attribution && <span>{review.attribution}</span>}
    <span>{review.license_note}</span>
    {pendingTiles && <span>Individual tiles are checked before download.</span>}
    <div>{review.terms_urls?.filter(url => url.startsWith('https://')).map(url =>
      <a key={url} href={url} target="_blank" rel="noreferrer">{new URL(url).hostname.replace(/^www\./, '')} ↗</a>
    )}</div>
  </div>
}
