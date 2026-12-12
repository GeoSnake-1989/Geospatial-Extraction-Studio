import { useEffect, useState } from 'react'
import { api } from '../api'

export function SavedReview() {
  const [report, setReport] = useState<Awaited<ReturnType<typeof api.review>>>()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let cancelled = false
    setFailed(false)
    setReport(undefined)
    api.review().then(data => { if (!cancelled) setReport(data) })
      .catch(() => { if (!cancelled) setFailed(true) })
    return () => { cancelled = true }
  }, [attempt])
  const flagged = report?.results.filter(row => row.issues.length) ?? []
  return <details className="studio-tools saved-review">
    <summary>{failed ? 'License check unavailable' : !report ? 'Checking saved licenses…' :
      (report.overdue ? 'Provider review due · ' : 'License records · ') + flagged.length + ' of ' + report.results.length + ' need review'}</summary>
    {report && <>
      <p>Provider review due {report.due}. Local checks cover dates and credits for rasters and attribution notices for OSM archives. Verify rights before sharing.</p>
      {flagged.map(row => <p key={row.kind + row.id}><b>{row.kind} · {row.label || row.id}</b> · {row.issues.join(' · ')}</p>)}
      {report.results.filter(row => row.retrospective && !row.issues.length).map(row =>
        <p key={row.kind + row.id}><b>{row.kind} · {row.label || row.id}</b> · Reviewed after download on {row.retrospective}</p>)}
    </>}
    <button className="tool" onClick={() => setAttempt(n => n + 1)}>Recheck saved records</button>
  </details>
}
