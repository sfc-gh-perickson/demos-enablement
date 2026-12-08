import { useState } from 'react'
import { createPortal } from 'react-dom'
import { healthColor, healthInk, LAYER_PILL, num, pct } from '../api'

export function Score({ v, n, title }) {
  return (
    <span className="score" title={title} style={{ background: healthColor(v), color: healthInk(v) }}>
      {v == null ? '—' : pct(v)}{n != null && <span style={{ opacity: 0.75, fontWeight: 500 }}> · {num(n)}</span>}
    </span>
  )
}


export function Kpi({ label, value, delta, tone }) {
  return (
    <div className="kpi">
      <div className="l">{label}</div>
      <div className="v" style={tone ? { color: `var(--${tone})` } : undefined}>{value}</div>
      {delta && <div className="d muted">{delta}</div>}
    </div>
  )
}

export function Card({ title, sub, right, children, className = '', style }) {
  return (
    <div className={`card ${className}`} style={style}>
      {(title || right) && (
        <div className="card-head">
          <div>
            {title && <h2>{title}</h2>}
            {sub && <div className="sub">{sub}</div>}
          </div>
          {right}
        </div>
      )}
      {children}
    </div>
  )
}

export function Head({ title, sub, right }) {
  return (
    <div className="page-head">
      <div><h1>{title}</h1>{sub && <div className="muted" style={{ marginTop: 6 }}>{sub}</div>}</div>
      {right}
    </div>
  )
}

export function ConceptPill({ id, name, layer, onClick }) {
  const l = layer || (id?.startsWith('biz.') ? 'business' : id?.startsWith('type.') ? 'intent_type' : id?.startsWith('cap.') ? 'capability' : '')
  return <span className={`pill ${LAYER_PILL[l] || 'p-gray'}`} title={id} onClick={onClick} style={onClick ? { cursor: 'pointer' } : undefined}>{name || id}</span>
}

export function Status({ s }) {
  const v = String(s ?? '').toLowerCase()
  const cls = ['confirmed', 'approved', 'done', 'frozen', 'success'].some((x) => v.startsWith(x)) ? 'p-teal'
    : ['rejected', 'retired', 'failed', 'error'].some((x) => v.startsWith(x)) ? 'p-coral'
      : ['proposed', 'pending', 'drafted', 'running'].some((x) => v.startsWith(x)) ? 'p-amber' : 'p-gray'
  return <span className={`pill ${cls}`}>{s ?? '—'}</span>
}

export function Empty({ children }) {
  return <div className="muted small" style={{ padding: 18, textAlign: 'center' }}>{children || 'Nothing here yet.'}</div>
}

export function Loading({ label = 'Loading from Snowflake…' }) {
  return <div className="loading"><span className="spin" /> {label}</div>
}

export function ErrorBox({ error }) {
  return <div className="card" style={{ borderColor: 'var(--coral)', color: '#B03A6F' }}>{error}</div>
}

export function Guard({ res, children }) {
  if (res.loading && !res.data) return <Loading />
  if (res.error) return <ErrorBox error={res.error} />
  return children(res.data)
}

// Rendered on document.body so a drawer opened from the sidebar (a sticky stacking context) is never hidden under
// panels on the page; the one opened last sits on top.
export function Drawer({ onClose, children, wide }) {
  return createPortal(
    <>
      <div className="overlay" onClick={onClose} />
      <div className={`drawer${wide ? ' drawer-wide' : ''}`}>
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <button className="btn" onClick={onClose}>Close ✕</button>
        </div>
        {children}
      </div>
    </>, document.body)
}

// Generic table: cols = [{k, label, f?: (row) => node}]
export function Table({ rows, cols, onRow, max = 500 }) {
  if (!rows?.length) return <Empty />
  return (
    <div style={{ overflowX: 'auto' }}>
      <table className="t">
        <thead><tr>{cols.map((c) => <th key={c.k}>{c.label ?? c.k}</th>)}</tr></thead>
        <tbody>
          {rows.slice(0, max).map((r, i) => (
            <tr key={i} onClick={onRow ? () => onRow(r) : undefined} style={onRow ? { cursor: 'pointer' } : undefined}>
              {cols.map((c) => <td key={c.k}>{c.f ? c.f(r) : fmt(r[c.k])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function fmt(v) {
  if (v == null) return '—'
  if (typeof v === 'object') return <span className="mono small">{JSON.stringify(v).slice(0, 160)}</span>
  return String(v)
}

// Click-to-sort table headers: const { by, Th } = useSort(key); by(rows, (row, key) => value); <Th k="key">Label</Th>
export function useSort(initial, dir0 = 'desc') {
  const [sort, setSort] = useState({ key: initial, dir: dir0 })
  const by = (rows, get) => [...rows].sort((a, b) => {
    const x = get(a, sort.key), y = get(b, sort.key)
    if (x == null && y == null) return 0
    if (x == null) return 1
    if (y == null) return -1
    const c = typeof x === 'string' ? x.localeCompare(y) : x - y
    return sort.dir === 'asc' ? c : -c
  })
  const Th = ({ k, children, style }) => (
    <th style={{ cursor: 'pointer', userSelect: 'none', whiteSpace: 'nowrap', ...style }} onClick={() => setSort({ key: k, dir: sort.key === k && sort.dir === 'desc' ? 'asc' : 'desc' })}>
      {children}{sort.key === k ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}</th>)
  return { by, Th }
}
