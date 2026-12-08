import { useEffect, useState } from 'react'

// ?agent=DB.SCHEMA.AGENT in the URL (shareable links) wins over the last agent picked in this browser
const URL_AGENT = new URLSearchParams(window.location.search).get('agent')
if (URL_AGENT) localStorage.setItem('flywheel.agent', URL_AGENT.toUpperCase())
let AGENT = localStorage.getItem('flywheel.agent') || ''
export const getAgent = () => AGENT
export const setAgent = (a) => { AGENT = a; localStorage.setItem('flywheel.agent', a) }
// 'prod' = only the production alias; 'all' = every agent version (V0..Vn, experiment aliases)
let VERSIONS = localStorage.getItem('flywheel.versions') || 'prod'
export const getVersions = () => VERSIONS
export const setVersions = (v) => { VERSIONS = v; localStorage.setItem('flywheel.versions', v) }

export async function api(path, opts = {}) {
  const sep = path.includes('?') ? '&' : '?'
  const url = `/api${path}${sep}versions=${VERSIONS}${AGENT ? `&agent=${encodeURIComponent(AGENT)}` : ''}`
  const r = await fetch(url, {
    headers: { 'content-type': 'application/json', 'x-flywheel': '1' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  })
  if (!r.ok) {
    const t = await r.text()
    let detail = t
    try { const j = JSON.parse(t); detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j) } catch { /* plain text */ }
    throw new Error(r.status >= 500 && !detail ? 'The server hit an error; see the server log.' : String(detail).slice(0, 300))
  }
  return r.json()
}

export function useApi(path, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: true })
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    let alive = true
    setState((s) => ({ ...s, loading: true }))
    api(path)
      .then((data) => alive && setState({ data, error: null, loading: false }))
      .catch((error) => alive && setState({ data: null, error: String(error), loading: false }))
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, nonce, AGENT, VERSIONS, ...deps])
  const reload = () => setNonce((n) => n + 1)
  // optimistic edit: change the shown data now, then refetch in the background (Guard keeps the patched data on screen)
  const patch = (fn) => setState((s) => (s.data ? { ...s, data: fn(s.data) } : s))
  return { ...state, reload, patch }
}

// Run a write after an optimistic patch: refetch either way, so a failure puts the server's state back on screen.
export async function commit(r, call, onError) {
  try { await call() } catch (e) { if (onError) onError(String(e.message || e)); else console.error(e) } finally { r.reload() }
}

// Poll a background job (/api/jobs/<id>) until it leaves RUNNING.
export function useJob(jobId, ms = 2500) {
  const [job, setJob] = useState(null)
  useEffect(() => {
    if (!jobId) return undefined
    let alive = true
    let fails = 0
    const tick = () => api(`/jobs/${jobId}`).then((j) => {
      if (!alive) return
      fails = 0
      setJob(j)
      if (j.status === 'RUNNING') setTimeout(tick, ms)
    }).catch((e) => {
      if (!alive) return
      // a restarted server forgets its jobs (404) and a dropped connection keeps failing: stop and say so
      if (++fails >= 5 || /unknown job/.test(String(e))) setJob({ job_id: jobId, status: 'FAILED', error: `Lost track of this job: ${e.message || e}`, log: [] })
      else setTimeout(tick, ms * 2)
    })
    tick()
    return () => { alive = false }
  }, [jobId, ms])
  return job
}

export const pct = (v, d = 0) => (v == null ? '—' : `${(Number(v) * 100).toFixed(d)}%`)
export const num = (v, d = 0) => (v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }))
export const fmtDate = (v) => (v ? String(v).slice(0, 10) : '—')
export const fmtTs = (v) => (v ? String(v).replace('T', ' ').slice(0, 19) : '—')
export const short = (s, n = 120) => (s == null ? '' : String(s).length > n ? `${String(s).slice(0, n)}…` : String(s))

export const LAYER_COLORS = { business: '#0f9d8f', intent_type: '#6d5bd0', capability: '#e9a23b' }
export const LAYER_PILL = { business: 'p-teal', intent_type: 'p-violet', capability: 'p-amber' }
export const PALETTE = ['#0f9d8f', '#6d5bd0', '#e9a23b', '#3b82c4', '#ef6f5e', '#16a34a', '#be185d', '#64748b']

// 0..1 score -> red (bad) .. amber .. green (good); null -> grey (untested)
export function healthColor(v) {
  if (v == null || Number.isNaN(Number(v))) return '#cbd5e1'
  const x = Math.max(0, Math.min(1, Number(v)))
  const stops = [[0, [220, 38, 38]], [0.5, [233, 162, 59]], [0.75, [190, 201, 72]], [1, [15, 157, 143]]]
  let i = 0
  while (i < stops.length - 2 && x > stops[i + 1][0]) i++
  const [a, ca] = stops[i], [b, cb] = stops[i + 1]
  const t = (x - a) / (b - a || 1)
  return `rgb(${ca.map((c, k) => Math.round(c + (cb[k] - c) * t)).join(',')})`
}
// readable text color on top of healthColor
export const healthInk = (v) => (v == null ? '#475569' : Number(v) < 0.35 || Number(v) > 0.85 ? 'white' : '#1d2733')

// data assets observed in tool calls (TRACE_ASSETS)
export const ASSET_STYLE = {
  SEMANTIC_VIEW: { label: 'Semantic view', color: '#0f2a44', pill: 'p-gray' },
  METRIC: { label: 'SV metric', color: '#3b82c4', pill: 'p-sky' },
  DIMENSION: { label: 'SV dimension', color: '#64748b', pill: 'p-gray' },
  FACT: { label: 'SV fact', color: '#64748b', pill: 'p-gray' },
  VERIFIED_QUERY: { label: 'Verified query', color: '#16a34a', pill: 'p-teal' },
  ONTOLOGY_TERM: { label: 'Business Ontology term', color: '#be185d', pill: 'p-coral' },
  SENSE: { label: 'Cortex Sense', color: '#6d5bd0', pill: 'p-violet' },
  BASE_TABLE: { label: 'Base table', color: '#94a3b8', pill: 'p-gray' },
  SEARCH: { label: 'Search', color: '#94a3b8', pill: 'p-gray' },
  CHART: { label: 'Chart', color: '#e9a23b', pill: 'p-amber' },
}
export const assetStyle = (a) => ASSET_STYLE[a?.ASSET_TYPE === 'SV_MEMBER' || a?.type === 'SV_MEMBER' ? (a.ASSET_KIND || a.kind) : (a?.ASSET_TYPE || a?.type)] || ASSET_STYLE.BASE_TABLE
export const isAssetId = (id) => /^(m|sv|vqr|bo|sense|t|lt|chart|search|tool):/.test(String(id || ''))
