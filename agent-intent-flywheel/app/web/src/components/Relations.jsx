import { fit, textW } from './textfit'
import { useMemo, useState } from 'react'
import { num, useApi } from '../api'
import { ErrorBox, Loading } from './ui'

// Columns of the ontology view, left to right: the concept and its neighbours, how the agent answered it (tools, terms,
// verified queries), the semantic-view members it used grouped by role, the logical tables, the physical tables.
const ROLE_ORDER = ['measured by', 'filtered by', 'broken down by', 'returns']
const HOW = ['asked via', 'defined by', 'answered with', 'looked up in', 'charted with']
const TYPE_STYLE = {
  concept: { fill: '#334155', text: '#fff', shape: 'pill' },
  tool: { fill: '#fff', stroke: '#64748b', shape: 'box' },
  'ontology term': { fill: '#f1f5f9', stroke: '#334155', shape: 'box' },
  'verified query': { fill: '#fff', stroke: '#334155', shape: 'box', dash: '3 2' },
  'context lookup': { fill: '#fff', stroke: '#64748b', shape: 'box' },
  chart: { fill: '#fff', stroke: '#cbd5e1', shape: 'box' },
  metric: { fill: '#fff', stroke: '#334155', shape: 'box' },
  dimension: { fill: '#fff', stroke: '#94a3b8', shape: 'box' },
  fact: { fill: '#fff', stroke: '#94a3b8', shape: 'box' },
  'declared member': { fill: '#fff', stroke: '#94a3b8', shape: 'box', dash: '4 3' },
  'logical table': { fill: '#f8fafc', stroke: '#cbd5e1', shape: 'box' },
  'physical table': { fill: '#f8fafc', stroke: '#cbd5e1', shape: 'box' },
  'semantic view': { fill: '#f8fafc', stroke: '#cbd5e1', shape: 'box' },
}
const W = 1040, COLX = [20, 250, 470, 710, 880], COLW = [190, 180, 200, 150, 150], ROWH = 26

function build(d, perRole) {
  const N = Object.fromEntries(d.nodes.map((n) => [n.id, n]))
  const focus = d.nodes.find((n) => n.focus)
  const out = (p) => d.triples.filter((t) => t.s === focus.id && t.p === p && N[t.o])
  const how = HOW.flatMap((p) => out(p).map((t) => ({ ...t, node: N[t.o] })))
  const roles = ROLE_ORDER.map((p) => ({ p, items: out(p).sort((a, b) => (b.traces || 0) - (a.traces || 0)) }))
    .filter((r) => r.items.length)
  const declared = d.triples.find((t) => t.p === 'declared as')
  const neigh = d.triples.filter((t) => (t.s === focus.id || t.o === focus.id) && N[t.s]?.type === 'concept' && N[t.o]?.type === 'concept')
  const pos = {}
  // column 2: members by role (top N each, with a band header)
  let y = 40
  const bands = []
  roles.forEach((r) => {
    const items = r.items.slice(0, perRole)
    bands.push({ p: r.p, y, more: r.items.length - items.length })
    y += 20
    items.forEach((t) => { pos[`${r.p}|${t.o}`] = { x: COLX[2], y, id: t.o, t }; y += ROWH + 4 })
    y += 12
  })
  if (declared && !declared.declared_used) { bands.push({ p: 'declared as (never used)', y }); y += 20; pos[`declared|${declared.o}`] = { x: COLX[2], y, id: declared.o, t: declared }; y += ROWH + 16 }
  const H = Math.max(y, 120 + how.length * 40, 170 + neigh.length * 46)
  // column 1: how it was answered
  how.forEach((t, i) => { pos[`how|${t.o}`] = { x: COLX[1], y: 60 + i * 40, id: t.o, t } })
  // column 0: focus in the middle, neighbours above/below
  const fy = H / 2 - 14
  pos.focus = { x: COLX[0], y: fy, id: focus.id }
  neigh.forEach((t, i) => {
    const other = t.s === focus.id ? t.o : t.s
    const k = i % 2 ? -1 : 1
    pos[`n|${other}`] = { x: COLX[0], y: fy + k * (64 + Math.floor(i / 2) * 44), id: other, t }
  })
  // columns 3/4: logical tables and physical tables for the members shown
  const lt = {}, pt = {}
  Object.values(pos).filter((p) => p.x === COLX[2]).forEach((p) => {
    const e = d.triples.find((t) => t.s === p.id && t.p === 'in')
    if (e) {
      lt[e.o] = lt[e.o] || { ys: [], members: [] }
      lt[e.o].ys.push(p.y); lt[e.o].members.push(p)
      const b = d.triples.find((t) => t.s === e.o && t.p === 'backed by')
      if (b) {
        pt[b.o] = pt[b.o] || { from: new Set() }
        pt[b.o].from.add(e.o)
      }
    }
  })
  let ly = 40
  Object.entries(lt).sort((a, b) => Math.min(...a[1].ys) - Math.min(...b[1].ys)).forEach(([id, v]) => {
    const yy = Math.max(ly, v.ys.reduce((s, x) => s + x, 0) / v.ys.length)
    pos[`lt|${id}`] = { x: COLX[3], y: yy, id }; ly = yy + ROWH + 10
    const sv = d.triples.find((t) => t.s === id && t.p === 'part of')
    v.sv = sv?.o
  })
  Object.entries(pt).forEach(([id, v]) => {
    const ys = [...v.from].map((l) => pos[`lt|${l}`]?.y).filter((x) => x != null)
    pos[`pt|${id}`] = { x: COLX[4], y: ys.reduce((s, x) => s + x, 0) / Math.max(1, ys.length), id }
  })
  return { N, focus, pos, bands, H, lt, pt, how, neigh, declared }
}

export function RelationsView({ conceptId, setSel }) {
  const r = useApi(`/ontology/relations?concept_id=${encodeURIComponent(conceptId)}`, [conceptId])
  const [perRole, setPerRole] = useState(6)
  const [hover, setHover] = useState(null)
  const L = useMemo(() => (r.data ? build(r.data, perRole) : null), [r.data, perRole])
  if (r.loading && !r.data) return <Loading />
  if (r.error) return <ErrorBox error={r.error} />
  const d = r.data
  const { N, pos, bands, H } = L
  const box = (key, p, w) => {
    const n = N[p.id] || { label: p.id, type: 'concept' }
    const st = TYPE_STYLE[n.type] || TYPE_STYLE.tool
    const isFocus = key === 'focus'
    const gov = p.t?.governed
    const unusedDecl = p.t?.p === 'declared as' && !p.t.declared_used
    const on = !hover || hover === key || hover === p.id
    const clickId = n.type === 'concept' ? p.id.replace(/^c:/, '') : p.id
    return (
      <g key={key} opacity={on ? 1 : 0.35} style={{ cursor: clickId ? 'pointer' : 'default' }}
        onMouseEnter={() => setHover(key)} onMouseLeave={() => setHover(null)}
        onClick={(e) => { e.stopPropagation(); if (clickId) setSel(clickId) }}>
        <title>{`${n.label} (${n.type})${n.fqn ? '\n' + n.fqn : ''}${p.t?.prod ? `\n${p.t.p}: used for ${p.t.prod} production questions` : ''}${gov ? '\ngoverned definition of this concept' : ''}`}</title>
        <rect x={p.x} y={p.y} width={w} height={isFocus ? 30 : 22} rx={st.shape === 'pill' ? 15 : 4}
          fill={isFocus ? '#0f172a' : st.fill} stroke={unusedDecl ? '#B03A6F' : st.stroke || 'none'} strokeWidth={gov ? 2 : 1} strokeDasharray={st.dash} />
        <text x={p.x + 8} y={p.y + (isFocus ? 19 : 15)} className="rv-t" fill={isFocus || n.type === 'concept' ? '#fff' : '#1e293b'}
          style={{ fontWeight: isFocus || gov ? 700 : 500 }}>{fit(n.label, w - 8 - (p.t?.prod ? textW(p.t.prod, '10.5px Inter, system-ui, sans-serif') + 12 : 8),
            `${isFocus || gov ? 700 : 500} 11.5px Inter, system-ui, sans-serif`)}</text>
        {p.t?.prod ? <text x={p.x + w - 6} y={p.y + 15} textAnchor="end" className="rv-n">{p.t.prod}</text> : null}
      </g>
    )
  }
  const f = pos.focus
  const curve = (x1, y1, x2, y2) => `M${x1},${y1} C${(x1 + x2) / 2},${y1} ${(x1 + x2) / 2},${y2} ${x2},${y2}`
  const maxT = Math.max(1, ...d.triples.map((t) => t.traces || 0))
  const sw = (t) => 0.8 + 3 * ((t?.traces || 0) / maxT)
  return (
    <div>
      <div className="row small" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
        <span><b>{d.concept.name}</b>: {num(d.totals.N_PROD)} production questions. How it performs is on the right.</span>
        <span className="muted">members per relationship <select value={perRole} onChange={(e) => setPerRole(Number(e.target.value))}>{[4, 6, 10, 20].map((n) => <option key={n}>{n}</option>)}</select></span>
      </div>
      <svg viewBox={`0 0 ${W} ${H + 10}`} style={{ width: '100%', height: 'auto', background: '#fff' }}>
        {['Concept', 'How it was answered', 'Semantic-view members used', 'Logical table', 'Physical table'].map((h, i) =>
          <text key={h} x={COLX[i]} y={18} className="dg-h">{h.toUpperCase()}</text>)}
        {/* edges */}
        {Object.entries(pos).map(([k, p]) => {
          if (k === 'focus') return null
          if (k.startsWith('n|')) return <path key={'e' + k} d={curve(f.x + 95, f.y + 15, p.x + 95, p.y + 11)} fill="none" stroke={p.t.p.includes('confused') ? '#FF9F36' : '#94a3b8'} strokeDasharray="4 3" />
          if (k.startsWith('how|') || p.x === COLX[2]) return <path key={'e' + k} d={curve(f.x + COLW[0], f.y + 15, p.x, p.y + 11)} fill="none"
            stroke={p.t?.p === 'declared as' ? '#B03A6F' : '#cbd5e1'} strokeWidth={sw(p.t)} opacity={!hover || hover === k ? 1 : 0.25} />
          if (k.startsWith('lt|')) return L.lt[p.id].members.map((m, i) => <path key={'e' + k + i} d={curve(m.x + COLW[2], m.y + 11, p.x, p.y + 11)} fill="none" stroke="#e2e8f0" />)
          if (k.startsWith('pt|')) return [...L.pt[p.id].from].map((l) => pos[`lt|${l}`] && <path key={'e' + k + l} d={curve(pos[`lt|${l}`].x + COLW[3], pos[`lt|${l}`].y + 11, p.x, p.y + 11)} fill="none" stroke="#e2e8f0" />)
          return null
        })}
        {/* relationship labels */}
        {Object.entries(pos).filter(([k]) => k.startsWith('n|')).map(([k, p]) => <text key={'l' + k} x={p.x + 4} y={p.y - 3} className="dg-k">{p.t.s === L.focus.id ? p.t.p : `${p.t.p} ← (points to this concept)`}</text>)}
        {L.how.map((t) => <text key={'lh' + t.o} x={COLX[1]} y={pos[`how|${t.o}`].y - 3} className="dg-k">{t.p}</text>)}
        {bands.map((b) => <text key={b.p} x={COLX[2]} y={b.y + 13} className="rv-band" fill={b.p.includes('never') ? '#B03A6F' : undefined}>{b.p}{b.more > 0 ? ` (+${b.more} more)` : ''}</text>)}
        {/* nodes */}
        {Object.entries(pos).map(([k, p]) => box(k, p, k === 'focus' || k.startsWith('n|') ? COLW[0] : COLW[COLX.indexOf(p.x)]))}
      </svg>
      <div className="row small muted" style={{ gap: 14, marginTop: 6, flexWrap: 'wrap' }}>
        <span>Number on a node = production questions about this concept whose answer used it.</span>
        <span>Line width = how often it was used. Bold outline = the concept's governed definition (counts as “used to answer”). Dashed red = declared in the ontology but never used.</span>
      </div>
      <Triples d={d} setSel={setSel} />
    </div>
  )
}

function Triples({ d, setSel }) {
  const [all, setAll] = useState(false)
  const [q, setQ] = useState('')
  const [shut, setShut] = useState({})          // relationship -> collapsed
  const N = Object.fromEntries(d.nodes.map((n) => [n.id, n]))
  const needle = q.trim().toLowerCase()
  const rows = d.triples.filter((t) => (all || !t.structural || t.declared || t.p === 'declared as')
    && (!needle || [N[t.s]?.label, t.p, (N[t.o] || {}).label, (N[t.o] || {}).fqn].some((x) => String(x || '').toLowerCase().includes(needle))))
  // one group per relationship, most-used first; inside a group, rows with the most production questions first
  const groups = Object.entries(rows.reduce((m, t) => { (m[t.p] = m[t.p] || []).push(t); return m }, {}))
    .map(([p, ts]) => [p, ts.sort((a, b) => (b.prod || 0) - (a.prod || 0))])
    .sort((a, b) => b[1].reduce((n, t) => n + (t.prod || 0), 0) - a[1].reduce((n, t) => n + (t.prod || 0), 0) || b[1].length - a[1].length)
  const source = (t) => (t.declared || t.p === 'declared as' ? (t.p === 'declared as' && !t.declared_used ? <span className="bad-text">declared, never used</span> : 'declared in ontology')
    : t.structural ? 'semantic view structure' : t.governed ? 'tool calls · governed definition' : t.p === 'asked together with' ? 'questions' : 'tool calls')
  return (
    <div style={{ marginTop: 14 }}>
      <div className="row" style={{ justifyContent: 'space-between', gap: 8 }}>
        <h4 style={{ margin: '4px 0' }}>Relationships ({rows.length})</h4>
        <div className="row" style={{ gap: 10 }}>
          <input className="rel-q" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by concept, relationship or object" />
          <label className="small"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> include structure (member → table → semantic view)</label>
        </div>
      </div>
      <div className="rel-scroll">
        <table className="t plain small rel-t">
          <colgroup><col style={{ width: '22%' }} /><col style={{ width: '34%' }} /><col style={{ width: '12%' }} /><col style={{ width: '12%' }} /><col style={{ width: '20%' }} /></colgroup>
          <thead><tr><th>Subject</th><th>Object</th><th>Object type</th><th>Production questions</th><th>Source</th></tr></thead>
          {groups.map(([p, ts]) => (
            <tbody key={p}>
              <tr className="rel-group click" onClick={() => setShut((x) => ({ ...x, [p]: !x[p] }))}>
                <td colSpan={5}>{shut[p] ? '▸' : '▾'} <b>{p}</b> <span className="muted">{ts.length}</span></td></tr>
              {!shut[p] && ts.map((t, i) => {
                const o = N[t.o] || { label: t.o }
                const clickable = !t.o.startsWith('lt:') && !t.o.startsWith('t:')
                return (
                  <tr key={i} className={clickable ? 'click' : ''} onClick={clickable ? () => setSel(o.type === 'concept' ? t.o.replace(/^c:/, '') : t.o) : undefined}>
                    <td>{N[t.s]?.label}</td>
                    <td><span className="rel-obj">{o.label}</span>{o.fqn ? <div className="muted rel-fqn">{o.fqn}</div> : null}</td>
                    <td className="muted">{o.type}</td>
                    <td>{t.prod != null ? num(t.prod) : <span className="muted">–</span>}</td>
                    <td className="muted">{source(t)}</td>
                  </tr>)
              })}
            </tbody>))}
          {!groups.length && <tbody><tr><td colSpan={5} className="muted">No relationships match.</td></tr></tbody>}
        </table>
      </div>
    </div>
  )
}
