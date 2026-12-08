import { fit, textW } from '../components/textfit'
import { useEffect, useMemo, useRef, useState } from 'react'
import { api, commit, isAssetId, num, useApi } from '../api'
import AssetPanel from '../components/AssetPanel'
import ConceptPanel from '../components/ConceptPanel'
import { RelationsView } from '../components/Relations'
import { Card, Drawer, ErrorBox, Head, Loading } from '../components/ui'
import { TraceDrawer } from './Traces'

const PANEL_DEFAULT = 520
const F_ITEM = '12.5px Inter, system-ui, sans-serif', F_ITEM_B = '600 12.5px Inter, system-ui, sans-serif'
const F_KIND = '11px Inter, system-ui, sans-serif', F_BOX = '10.5px Inter, system-ui, sans-serif'

const W = 940, ROW = 30, GROUP_GAP = 30, TOP = 34, LX = 16, LW = 270, RX = 600, RW = 324

function layout(d) {
  // left: data sources (semantic view / ontology / Cortex Sense), each a box of the items that answered something
  const left = {}, boxes = []
  let y = TOP
  d.groups.forEach((g) => {
    const h = 26 + g.items.length * ROW
    boxes.push({ ...g, y, h })
    g.items.forEach((it, i) => { left[it.id] = { y: y + 26 + i * ROW + ROW / 2, it } })
    y += h + GROUP_GAP
  })
  // right: business concepts that production asked about or that something answered; the rest are listed below
  const shown = d.concepts.filter((c) => c.prod_questions || c.answered_by.length || c.flags.length)
  const right = {}
  const step = Math.max(ROW, (Math.max(y - GROUP_GAP, TOP + shown.length * ROW) - TOP) / Math.max(1, shown.length))
  shown.forEach((c, i) => { right[c.id] = { y: TOP + i * step + step / 2, c } })
  return { left, right, boxes, shown, height: Math.max(y, TOP + shown.length * step) + 10 }
}

function Diagram({ d, sel, setSel }) {
  const [hover, setHover] = useState(null)
  const L = useMemo(() => layout(d), [d])
  const focus = hover || sel
  const linked = new Set(focus ? d.links.filter((l) => l.asset === focus || l.concept === focus).flatMap((l) => [l.asset, l.concept]) : [])
  const maxT = Math.max(1, ...d.links.map((l) => l.traces))
  return (
    <svg viewBox={`0 0 ${W} ${L.height}`} style={{ width: '100%', height: 'auto' }} onClick={() => setSel(null)}>
      <text x={LX} y={16} className="dg-h">WHAT ANSWERED (from tool calls)</text>
      <text x={RX} y={16} className="dg-h">BUSINESS CONCEPTS</text>
      {d.links.map((l, i) => {
        const a = L.left[l.asset], b = L.right[l.concept]
        if (!a || !b) return null
        const on = focus && (l.asset === focus || l.concept === focus)
        const x1 = LX + LW, x2 = RX - 6
        return <path key={i} d={`M${x1},${a.y} C${x1 + 140},${a.y} ${x2 - 140},${b.y} ${x2},${b.y}`} fill="none"
          stroke={on ? '#11567F' : '#cbd5e1'} strokeWidth={on ? 2 : 0.8 + 2.2 * (l.traces / maxT)} opacity={focus && !on ? 0.25 : 1} />
      })}
      {L.boxes.map((g) => (
        <g key={g.id}>
          <rect x={LX} y={g.y} width={LW} height={g.h} rx={10} fill="#fff" stroke="#e5e9f0" />
          <text x={LX + 12} y={g.y + 17} className="dg-g">{fit(g.label, LW - 24 - textW(g.kind === 'semantic_view' ? 'semantic view' : g.kind === 'ontology' ? 'glossary' : 'context', F_KIND) - 12, '700 12.5px Inter, system-ui, sans-serif')}<title>{g.label}</title></text>
          <text x={LX + LW - 10} y={g.y + 17} textAnchor="end" className="dg-k">{g.kind === 'semantic_view' ? 'semantic view' : g.kind === 'ontology' ? 'glossary' : 'context'}</text>
        </g>))}
      {Object.entries(L.left).map(([id, { y, it }]) => {
        const on = !focus || id === focus || linked.has(id)
        return (
          <g key={id} opacity={on ? 1 : 0.35} style={{ cursor: 'pointer' }} onClick={(e) => { e.stopPropagation(); setSel(id) }}
            onMouseEnter={() => setHover(id)} onMouseLeave={() => setHover(null)}>
            <rect x={LX + 6} y={y - ROW / 2 + 3} width={LW - 12} height={ROW - 6} rx={6} fill={id === sel ? '#eef4fb' : 'transparent'} />
            <circle cx={LX + LW} cy={y} r={3.5} fill="#94a3b8" />
            <text x={LX + 14} y={y + 4} className="dg-i">{fit(it.name, LW - 12 - 14 - textW(it.type, F_KIND) - 14, F_ITEM)}<title>{it.name}</title></text>
            <text x={LX + LW - 12} y={y + 4} textAnchor="end" className="dg-k">{it.type}</text>
          </g>)
      })}
      {Object.entries(L.right).map(([id, { y, c }]) => {
        const on = !focus || id === focus || linked.has(id)
        return (
          <g key={id} opacity={on ? 1 : 0.35} style={{ cursor: 'pointer' }} onClick={(e) => { e.stopPropagation(); setSel(id) }}
            onMouseEnter={() => setHover(id)} onMouseLeave={() => setHover(null)}>
            <rect x={RX} y={y - ROW / 2 + 3} width={RW} height={ROW - 6} rx={6} fill={id === sel ? '#eef4fb' : '#fff'} stroke={c.flags.length ? '#F3C6DA' : '#e5e9f0'} />
            <circle cx={RX - 6} cy={y} r={3.5} fill="#94a3b8" />
            <text x={RX + 10} y={y + 4} className="dg-i" style={{ fontWeight: 600 }}>{fit(c.name, RW - 20 - textW(c.flags.length ? c.flags[0].toLowerCase() : `${num(c.prod_questions)} questions`, F_KIND) - 14, F_ITEM_B)}<title>{c.name}</title></text>
            <text x={RX + RW - 10} y={y + 4} textAnchor="end" className={c.flags.length ? 'dg-flag' : 'dg-k'}>
              {c.flags.length ? c.flags[0].toLowerCase() : `${num(c.prod_questions)} questions`}</text>
          </g>)
      })}
    </svg>
  )
}


// Force layout run once, deterministically (seeded positions), so the picture is stable between renders.
function forceLayout(nodes, edges, W, H) {
  const P = nodes.map((n, i) => {
    const a = (i / nodes.length) * Math.PI * 2
    const r = n.kind === 'concept' ? 0.28 : 0.42
    return { ...n, x: W / 2 + Math.cos(a) * W * r, y: H / 2 + Math.sin(a) * H * r, vx: 0, vy: 0 }
  })
  const idx = Object.fromEntries(P.map((p, i) => [p.id, i]))
  const E = edges.filter((e) => idx[e.s] != null && idx[e.t] != null)
  for (let it = 0; it < 320; it++) {
    const cool = 1 - it / 320
    for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
      const a = P[i], b = P[j]
      let dx = a.x - b.x, dy = a.y - b.y
      const d2 = Math.max(dx * dx + dy * dy, 25), f = 2600 / d2
      const d = Math.sqrt(d2); dx /= d; dy /= d
      a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f
    }
    E.forEach((e) => {
      const a = P[idx[e.s]], b = P[idx[e.t]]
      const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1
      const f = (d - (e.len || 90)) * 0.02
      a.vx += (dx / d) * f; a.vy += (dy / d) * f; b.vx -= (dx / d) * f; b.vy -= (dy / d) * f
    })
    P.forEach((p) => {
      p.vx += (W / 2 - p.x) * 0.004; p.vy += (H / 2 - p.y) * 0.004
      p.x = Math.min(W - 60, Math.max(60, p.x + p.vx * 0.5 * cool)); p.y = Math.min(H - 24, Math.max(24, p.y + p.vy * 0.5 * cool))
      p.vx *= 0.6; p.vy *= 0.6
    })
  }
  return { P, idx, E }
}

const REL_LABEL = { PARENT_OF: 'part of', CONFUSABLE_WITH: 'often confused with', RELATED: 'related', GOVERNED_BY: 'governed by', ANSWERED_BY: 'answered by' }

const GROUP_STYLE = { semantic_view: { fill: '#eef6ff', stroke: '#60a5fa', label: 'semantic view' }, ontology: { fill: '#EFEAF6', stroke: '#9C86C4', label: 'glossary' },
  sense: { fill: '#FFF2E3', stroke: '#FFB766', label: 'context' } }
const EDGE_STYLE = { CONFUSABLE_WITH: { stroke: '#FF9F36', dash: '5 3' }, PARENT_OF: { stroke: '#64748b', dash: '' }, ANSWERED_BY: { stroke: '#cbd5e1', dash: '' } }

function Graph({ d, sel, setSel }) {
  const [hover, setHover] = useState(null)
  const [showData, setShowData] = useState(true)
  const [showCounts, setShowCounts] = useState(false)
  const W = 940, H = 640
  const G = useMemo(() => {
    const concepts = d.concepts.filter((c) => c.prod_questions || c.answered_by.length || c.flags.length
      || (d.concept_links || []).some((l) => l.src === c.id || l.dst === c.id))
    const cid = new Set(concepts.map((c) => c.id))
    const items = showData ? d.groups.flatMap((g) => g.items.map((it) => ({ ...it, group: g }))) : []
    const iid = new Set(items.map((i) => i.id))
    const nodes = [...concepts.map((c) => ({ id: c.id, kind: 'concept', c })), ...items.map((it) => ({ id: it.id, kind: 'data', it }))]
    const edges = [
      ...(d.concept_links || []).filter((l) => cid.has(l.src) && cid.has(l.dst)).map((l) => ({ s: l.src, t: l.dst, rel: l.rel, len: 130 })),
      ...d.links.filter((l) => cid.has(l.concept) && iid.has(l.asset)).map((l) => ({ s: l.concept, t: l.asset, rel: 'ANSWERED_BY', n: l.traces, len: 80 })),
    ]
    return forceLayout(nodes, edges, W, H)
  }, [d, showData])
  // positions you dragged override the layout; view box for pan / zoom
  const [moved, setMoved] = useState({})
  const [vb, setVb] = useState({ x: 0, y: 0, w: W, h: H })
  const [drag, setDrag] = useState(null)   // {id, dx, dy, sx, sy, moved} or {pan: true, cx, cy, vb}
  const svgRef = useRef(null)
  const pos = (p) => moved[p.id] || p
  const toSvg = (e) => {
    const svg = svgRef.current
    const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY
    return pt.matrixTransform(svg.getScreenCTM().inverse())
  }
  const down = (e, id) => {
    e.stopPropagation()
    const q = toSvg(e)
    if (id) { const p = pos(G.P[G.idx[id]]); setDrag({ id, dx: q.x - p.x, dy: q.y - p.y, sx: q.x, sy: q.y, moved: false }) }
    else setDrag({ pan: true, cx: e.clientX, cy: e.clientY, vb, moved: false })
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  const move = (e) => {
    if (!drag) return
    if (drag.pan) {
      const k = vb.w / (svgRef.current?.clientWidth || W)
      const nx = drag.vb.x - (e.clientX - drag.cx) * k, ny = drag.vb.y - (e.clientY - drag.cy) * k
      if (Math.abs(e.clientX - drag.cx) + Math.abs(e.clientY - drag.cy) > 3) drag.moved = true
      setVb({ ...vb, x: nx, y: ny }); return
    }
    const q = toSvg(e)
    if (!drag.moved && Math.hypot(q.x - drag.sx, q.y - drag.sy) < 4) return
    drag.moved = true
    setMoved((m) => ({ ...m, [drag.id]: { x: q.x - drag.dx, y: q.y - drag.dy } }))
  }
  const up = () => {
    if (drag && !drag.moved) { if (drag.id) setSel(drag.id); else setSel(null) }
    setDrag(null)
  }
  const wheel = (e) => {
    e.preventDefault()
    const q = toSvg(e), f = e.deltaY > 0 ? 1.12 : 1 / 1.12
    const w = Math.min(W * 3, Math.max(W / 4, vb.w * f)), h = (w * H) / W
    setVb({ x: q.x - ((q.x - vb.x) * w) / vb.w, y: q.y - ((q.y - vb.y) * h) / vb.h, w, h })
  }
  useEffect(() => {  // wheel must be non-passive to stop the page scrolling while zooming
    const el = svgRef.current
    if (!el) return undefined
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  })
  const maxQ = Math.max(1, ...d.concepts.map((c) => c.prod_questions))
  const focus = drag?.id || hover || sel
  const near = new Set(focus ? [focus, ...G.E.filter((e) => e.s === focus || e.t === focus).flatMap((e) => [e.s, e.t])] : [])
  const rOf = (p) => (p.kind === 'concept' ? 7 + 14 * Math.sqrt(p.c.prod_questions / maxQ) : 0)
  const boxLabel = (p) => fit(p.it.name, 170, F_BOX)
  const boxW = (p) => textW(boxLabel(p), F_BOX) + 18
  // clip an edge to the node outline so arrowheads sit on the border
  const ends = (a, b, pa, pb) => {
    const dx = b.x - a.x, dy = b.y - a.y, L = Math.hypot(dx, dy) || 1
    const cut = (p) => (p.kind === 'concept' ? rOf(p) + 2 : Math.min(boxW(p) / 2 / Math.max(Math.abs(dx / L), 0.01), 11 / Math.max(Math.abs(dy / L), 0.01)) + 2)
    const ca = cut(pa), cb = cut(pb)
    return { x1: a.x + (dx / L) * ca, y1: a.y + (dy / L) * ca, x2: b.x - (dx / L) * cb, y2: b.y - (dy / L) * cb }
  }
  return (
    <div>
      <div className="row small" style={{ justifyContent: 'space-between', marginBottom: 6, gap: 10, flexWrap: 'wrap' }}>
        <span className="row" style={{ gap: 12 }}>
          <label><input type="checkbox" checked={showData} onChange={(e) => setShowData(e.target.checked)} /> data that answered each concept</label>
          {showData && <label><input type="checkbox" checked={showCounts} onChange={(e) => setShowCounts(e.target.checked)} /> answer counts on every edge</label>}
        </span>
        <span className="row" style={{ gap: 8 }}>
          <span className="muted">drag nodes · drag background to pan · scroll to zoom · hover a node to label all its edges</span>
          <button className="btn sm" onClick={() => { setMoved({}); setVb({ x: 0, y: 0, w: W, h: H }) }}>Reset layout</button>
        </span>
      </div>
      <svg ref={svgRef} viewBox={`${vb.x} ${vb.y} ${vb.w} ${vb.h}`} className="og" style={{ width: '100%', height: 'auto', background: '#fff', cursor: drag?.pan ? 'grabbing' : 'grab', touchAction: 'none' }}
        onPointerDown={(e) => down(e, null)} onPointerMove={move} onPointerUp={up} onPointerLeave={() => drag && up()}>
        <defs>
          {['#64748b', '#cbd5e1', '#11567F', '#FF9F36'].map((c) => (
            <marker key={c} id={`ar${c.slice(1)}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0,0 L10,5 L0,10 z" fill={c} /></marker>))}
        </defs>
        {G.E.map((e, i) => {
          const pa = G.P[G.idx[e.s]], pb = G.P[G.idx[e.t]]
          const a = pos(pa), b = pos(pb)
          const touch = focus && (e.s === focus || e.t === focus)
          const on = !focus || touch
          const st = EDGE_STYLE[e.rel] || { stroke: '#64748b', dash: '' }
          const stroke = touch ? (e.rel === 'CONFUSABLE_WITH' ? '#FF9F36' : '#11567F') : st.stroke
          const L = ends(a, b, pa, pb)
          const answered = e.rel === 'ANSWERED_BY'
          const label = answered ? `${num(e.n)} answer${e.n === 1 ? '' : 's'}` : (REL_LABEL[e.rel] || e.rel.toLowerCase().replace(/_/g, ' '))
          const showLabel = touch || (answered ? showCounts : e.rel !== 'CONFUSABLE_WITH' || G.E.filter((x) => x.rel === 'CONFUSABLE_WITH').length <= 12)
          const mx = (L.x1 + L.x2) / 2, my = (L.y1 + L.y2) / 2
          return <g key={i} opacity={on ? 1 : 0.1}>
            <line {...L} stroke={stroke} strokeWidth={answered ? Math.min(4, 0.8 + Math.log2(1 + (e.n || 1)) * 0.55) : 1.6} strokeDasharray={st.dash || undefined}
              markerEnd={e.rel === 'CONFUSABLE_WITH' ? undefined : `url(#ar${stroke.slice(1)})`} />
            {showLabel && <text x={mx} y={my - 4} textAnchor="middle" className={`og-el ${answered ? 'n' : ''}`}>{label}</text>}
          </g>
        })}
        {G.P.map((p0) => {
          const p = { ...p0, ...pos(p0) }
          const on = !focus || near.has(p.id)
          const isSel = p.id === sel
          if (p.kind === 'concept') {
            const r = rOf(p)
            const bad = p.c.flags.length > 0
            return <g key={p.id} opacity={on ? 1 : 0.18} style={{ cursor: drag?.id === p.id ? 'grabbing' : 'pointer' }}
              onPointerDown={(ev) => down(ev, p.id)} onMouseEnter={() => setHover(p.id)} onMouseLeave={() => setHover(null)}>
              <title>{`${p.c.name}\n${p.c.prod_questions} production questions · ${p.c.eval_rows} eval questions${bad ? '\n' + p.c.flags.join(', ') : ''}`}</title>
              <circle cx={p.x} cy={p.y} r={r} fill={bad ? '#B03A6F' : '#334155'} stroke={isSel ? '#29B5E8' : '#fff'} strokeWidth={isSel ? 3.5 : 2} />
              <text x={p.x} y={p.y + 4} textAnchor="middle" className="og-n">{p.c.prod_questions || ''}</text>
              <text x={p.x} y={p.y + r + 13} textAnchor="middle" className="og-t" style={{ fontWeight: isSel ? 750 : 650 }}>{p.c.name}</text>
            </g>
          }
          const gs = GROUP_STYLE[p.it.group.kind] || GROUP_STYLE.semantic_view
          const label = boxLabel(p)
          const w = boxW(p)
          return <g key={p.id} opacity={on ? 1 : 0.18} style={{ cursor: drag?.id === p.id ? 'grabbing' : 'pointer' }}
            onPointerDown={(ev) => down(ev, p.id)} onMouseEnter={() => setHover(p.id)} onMouseLeave={() => setHover(null)}>
            <title>{`${p.it.full_name} (${p.it.type}, ${p.it.group.label})\nused in ${p.it.traces} answers`}</title>
            <rect x={p.x - w / 2} y={p.y - 11} width={w} height={22} rx={5} fill={gs.fill} stroke={isSel ? '#29B5E8' : gs.stroke} strokeWidth={isSel ? 2.5 : 1.2} />
            <text x={p.x} y={p.y + 4} textAnchor="middle" className="og-s">{label}</text>
          </g>
        })}
      </svg>
      <div className="row small muted" style={{ gap: 14, marginTop: 6, flexWrap: 'wrap' }}>
        <span><svg width="12" height="12"><circle cx="6" cy="6" r="5" fill="#334155" /></svg> concept (size and number = production questions)</span>
        <span><svg width="12" height="12"><circle cx="6" cy="6" r="5" fill="#B03A6F" /></svg> flagged</span>
        {showData && Object.values(GROUP_STYLE).map((g) => <span key={g.label}><svg width="14" height="12"><rect x="1" y="2" width="12" height="8" rx="2" fill={g.fill} stroke={g.stroke} /></svg> {g.label}</span>)}
        <span><svg width="26" height="8"><line x1="0" y1="4" x2="20" y2="4" stroke="#64748b" strokeWidth="1.6" /><path d="M19,1 L25,4 L19,7 z" fill="#64748b" /></svg> part of</span>
        <span><svg width="26" height="8"><line x1="0" y1="4" x2="26" y2="4" stroke="#FF9F36" strokeWidth="1.6" strokeDasharray="5 3" /></svg> often confused with</span>
        {showData && <span><svg width="26" height="8"><line x1="0" y1="4" x2="26" y2="4" stroke="#94a3b8" strokeWidth="2.5" /></svg> answered by (thicker = more answers)</span>}
      </div>
    </div>
  )
}

// Concepts the flywheel mined from questions it could not place (moved here from the old review queue).
const VERDICT = { new_concept: ['new concept', 'p-teal'], synonym_of_existing: ['synonym of an existing concept', 'p-amber'],
  merge: ['merge into an existing concept', 'p-amber'], noise: ['noise', 'p-gray'], reject: ['not a concept', 'p-gray'] }
const verdictOf = (x) => { const v = typeof x.JUDGE_VERDICT === 'string' ? (() => { try { return JSON.parse(x.JUDGE_VERDICT) } catch { return null } })() : x.JUDGE_VERDICT; return v || {} }

function useOntologyChanged(r) {
  useEffect(() => {
    const f = () => r.reload()
    window.addEventListener('flywheel:ontology-changed', f)
    return () => window.removeEventListener('flywheel:ontology-changed', f)
  })   // reload is recreated each render, so resubscribe each render
}

function ProposedConcepts() {
  const r = useApi('/review')
  const [err, setErr] = useState(null)
  const [open, setOpen] = useState(null)
  const [done, setDone] = useState(null)
  const act = (id, decision, payload) => {
    r.patch((d) => ({ ...d, proposals: d.proposals.map((p) => (p.PROPOSAL_ID === id ? { ...p, STATUS: decision } : p)) }))
    setOpen(null); setErr(null); setDone(null)
    commit(r, async () => {
      const res = await api(`/review/proposal/${id}`, { method: 'POST', body: { decision, payload } })
      let o = Array.isArray(res?.result) ? Object.values(res.result[0] || {})[0] : res?.result   // CALL returns [{PROC: result}]
      if (typeof o === 'string') { try { o = JSON.parse(o) } catch { o = {} } }
      o = o || {}
      setDone(decision === 'rejected' ? 'Rejected.'
        : `${decision === 'merged' ? 'Merged into' : 'Added'} ${o.concept_id || 'concept'}${o.linked_to ? `, linked to ${o.linked_to}` : ''}.`)
      window.dispatchEvent(new CustomEvent('flywheel:ontology-changed', { detail: decision === 'rejected' ? null : o.concept_id }))
    }, setErr)
  }
  // most promising first: the reviewer's score, then failure lift
  const rows = (r.data?.proposals || []).filter((x) => x.STATUS === 'proposed')
    .sort((a, b) => (verdictOf(b).score ?? 0) - (verdictOf(a).score ?? 0) || (b.FAILURE_LIFT || 0) - (a.FAILURE_LIFT || 0))
  if (!rows.length) return null
  return (
    <Card title={`Proposed concepts (${rows.length})`} style={{ marginTop: 16 }}
      sub="Clusters of questions the ontology describes poorly, drafted into a concept by AI_COMPLETE and assessed by a reviewer model. Click one to see the questions behind it, then approve, edit, merge into an existing concept or reject.">
      {err && <div className="small bad-text">{err}</div>}
      {done && <div className="small good-text">{done}</div>}
      <div className="pc-scroll">
        {rows.map((x) => {
          const v = verdictOf(x)
          const [label, tone] = VERDICT[v.verdict] || [v.verdict, 'p-gray']
          return (
            <div key={x.PROPOSAL_ID} className="pm-q click" onClick={() => setOpen(x.PROPOSAL_ID)}>
              <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8 }}>
                <div style={{ minWidth: 0 }}><b>{x.NAME}</b> <span className="small muted">· {x.MEMBER_COUNT} questions{x.FAILURE_LIFT ? ` · fails ${num(x.FAILURE_LIFT, 2)}× baseline` : ''}</span>
                  {label && <span className={`pill ${tone}`} style={{ marginLeft: 6 }}>{label}</span>}
                  <div className="small muted pc-desc">{x.DESCRIPTION}</div></div>
                <span className="row" style={{ gap: 4, flexWrap: 'nowrap' }} onClick={(e) => e.stopPropagation()}>
                  <button className="btn sm primary" onClick={() => act(x.PROPOSAL_ID, 'approved')}>Approve</button>
                  <button className="btn sm" onClick={() => act(x.PROPOSAL_ID, 'rejected')}>Reject</button></span>
              </div>
            </div>)
        })}
      </div>
      {open && <ProposalDrawer id={open} onClose={() => setOpen(null)} onDecide={(d, payload) => act(open, d, payload)} />}
    </Card>
  )
}

function ProposalDrawer({ id, onClose, onDecide }) {
  const r = useApi(`/review/proposal/${encodeURIComponent(id)}`)
  const [name, setName] = useState(null)
  const [desc, setDesc] = useState(null)
  const [mergeInto, setMergeInto] = useState('')
  const [trace, setTrace] = useState(null)
  return (
    <Drawer onClose={onClose} wide>
      {r.loading && !r.data ? <Loading /> : r.error ? <ErrorBox error={r.error} /> : (() => {
        const { proposal: p, questions, spans, concepts, nearest } = r.data
        const v = p.JUDGE_VERDICT || {}
        const L = p.LIFT_DETAIL || {}
        const [label, tone] = VERDICT[v.verdict] || [v.verdict, 'p-gray']
        const nm = name ?? p.NAME
        const ds = desc ?? p.DESCRIPTION
        const pct = (x) => (x == null ? '–' : `${Math.round(100 * x)}%`)
        return (<div className="prop">
          <div className="small muted">Proposed {p.LAYER} concept · {p.MEMBER_COUNT} questions · {Object.entries(p.POOL_REASONS || {}).map(([k, n]) => `${n} ${k.toLowerCase().replace('_', ' ')}`).join(', ')}</div>
          <label className="onb-f">Name<input value={nm} onChange={(e) => setName(e.target.value)} /></label>
          <label className="onb-f">Description<textarea rows={4} value={ds} onChange={(e) => setDesc(e.target.value)} /></label>
          {(p.SYNONYMS || []).length > 0 && <div className="pc-vocab">{p.SYNONYMS.map((x) => <span key={x} className="chip">{x}</span>)}</div>}

          <div className="grid g2" style={{ marginTop: 12, gap: 12 }}>
            <div className="prop-box"><div className="jd-lbl" style={{ marginTop: 0 }}>Why it was proposed</div>
              <table className="t plain small"><thead><tr><th></th><th>these questions</th><th>all traces</th></tr></thead><tbody>
                <tr><td>judged poorly</td><td>{pct(L.low_band_rate)}</td><td className="muted">{pct(L.low_band_baseline)}</td></tr>
                <tr><td>failed (any signal)</td><td>{pct(L.fail_rate)}</td><td className="muted">{pct(L.fail_rate_baseline)}</td></tr>
                <tr><td>rephrased</td><td>{pct(L.rephrase_rate)}</td><td className="muted">{pct(L.rephrase_baseline)}</td></tr>
                <tr><td>thumbs down</td><td>{pct(L.thumbs_down_rate)}</td><td className="muted">{pct(L.thumbs_down_baseline)}</td></tr>
              </tbody></table>
              <div className="small muted">{L.n_traces} questions here, against {num(L.baseline_traces)} traces overall.
                {L.n_traces < 10 ? ' Few questions: treat the rates as a hint, not evidence.' : ''}</div>
              {nearest && <div className="small" style={{ marginTop: 6 }}>Closest existing concept: <b>{nearest.NAME}</b>
                {L.draft?.relationship && L.draft.relationship !== 'NONE' ? <span className="muted"> (would be linked as {String(L.draft.relationship).toLowerCase().replace('_', ' ')})</span> : null}</div>}
            </div>
            <div className="prop-box"><div className="jd-lbl" style={{ marginTop: 0 }}>Reviewer model's assessment {label && <span className={`pill ${tone}`}>{label}</span>}</div>
              <div className="small row" style={{ gap: 12 }}><span>coherence <b>{num(v.coherence, 2)}</b></span><span>distinctness <b>{num(v.distinctness, 2)}</b></span><span>usefulness <b>{num(v.usefulness, 2)}</b></span></div>
              <div className="small prop-why">{String(v.rationale || '').replace(/\*\*/g, '')}</div>
            </div>
          </div>

          {p.LAYER === 'capability' && <div className="small muted" style={{ margin: '6px 0' }}>
            Drafted as an <b>agent behaviour</b> (something the agent must do, such as clarifying a relative date or declining), not a business term.
            If it is really a metric or entity, merge it into a business concept below. If the agent simply has no data for it, merge into <i>No governed path</i>.</div>}
          <div className="jd-lbl">Questions behind it</div>
          {questions.length ? questions.map((t) => (
            <div key={t.REQUEST_ID} className="pm-q click small" onClick={() => setTrace(t.REQUEST_ID)}>“{t.QUESTION}” <span className="muted">· {t.ALIAS} · {String(t.START_TS).slice(0, 10)}</span></div>))
            : <div className="small muted">The example traces are no longer available.</div>}
          {spans.length > 0 && <><div className="jd-lbl">Phrases that clustered together</div>
            <div className="pc-vocab">{spans.map((x) => <span key={x.SPAN} className="chip" title={`${x.N}×`}>{x.SPAN}{x.N > 1 ? ` ×${x.N}` : ''}</span>)}</div></>}

          <div className="prop-actions">
            <div className="row" style={{ gap: 8, alignItems: 'center' }}>
              <button className="btn primary" disabled={!nm?.trim()} onClick={() => onDecide('approved', { name: nm, description: ds })}>
                Approve{name != null || desc != null ? ' with edits' : ''}</button>
            </div>
            <div className="row" style={{ gap: 8, alignItems: 'center', marginTop: 8 }}>
              <select value={mergeInto || nearest?.CONCEPT_ID || ''} onChange={(e) => setMergeInto(e.target.value)}>
                <option value="">merge into…</option>
                {['business', 'capability'].map((l) => concepts.some((c) => c.LAYER === l) && (
                  <optgroup key={l} label={l === 'business' ? 'Business concepts (metrics, entities, definitions)' : 'Agent behaviours (tools, clarify, decline, no governed path)'}>
                    {concepts.filter((c) => c.LAYER === l).map((c) => <option key={c.CONCEPT_ID} value={c.CONCEPT_ID}>{c.NAME}</option>)}</optgroup>))}</select>
              <button className="btn" disabled={!(mergeInto || nearest?.CONCEPT_ID)} onClick={() => onDecide('merged', { merge_into: mergeInto || nearest?.CONCEPT_ID })}>
                Merge (adds its phrasings as synonyms)</button>
              <button className="btn" style={{ marginLeft: 'auto' }} onClick={() => onDecide('rejected')}>Reject</button>
            </div>
          </div>
          {trace && <TraceDrawer id={trace} onClose={() => setTrace(null)} />}
        </div>)
      })()}
    </Drawer>
  )
}

export default function Ontology() {
  const r = useApi('/ontology/map')
  useOntologyChanged(r)
  const [view, setView] = useState('relations')
  const [lastConcept, setLastConcept] = useState(null)
  const top = useRef(null)
  const [sel, setSel] = useState(null)
  useEffect(() => {   // after an approve or merge, show that concept and its relationships
    const f = (e) => { if (e.detail) { setLastConcept(e.detail); setSel(e.detail); top.current?.scrollIntoView({ behavior: 'smooth' }) } }
    window.addEventListener('flywheel:ontology-changed', f)
    return () => window.removeEventListener('flywheel:ontology-changed', f)
  }, [])
  const [panelW, setPanelW] = useState(() => Number(localStorage.getItem('flywheel.panelW')) || PANEL_DEFAULT)
  const savePanelW = (w) => { setPanelW(w); localStorage.setItem('flywheel.panelW', String(w)) }
  const startDrag = (e) => {
    e.preventDefault()
    const x0 = e.clientX, w0 = panelW
    const move = (ev) => savePanelW(Math.round(Math.min(window.innerWidth * 0.7, Math.max(340, w0 + (x0 - ev.clientX)))))
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); document.body.style.cursor = '' }
    document.body.style.cursor = 'col-resize'
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up)
  }
  if (r.loading && !r.data) return <Loading />
  if (r.error) return <ErrorBox error={r.error} />
  const d = r.data
  const noEvals = d.concepts.filter((c) => c.flags.includes('No eval questions')).length
  const failing = d.concepts.filter((c) => c.flags.includes('Fails most evals')).length
  const unasked = d.concepts.length - d.concepts.filter((c) => c.prod_questions || c.answered_by.length || c.flags.length).length
  const selected = sel || d.concepts[0]?.id
  const relConcept = !isAssetId(selected) && d.concepts.some((c) => c.id === selected) ? selected : (lastConcept || d.concepts[0]?.id)
  return (
    <>
      <div ref={top} />
      <Head title="Agent ontology"
        sub={<>The business concepts users ask this agent about, and the data its tool calls used to answer them
          ({d.versions === 'prod' ? <>production version <b>{d.prod_alias}</b></> : 'all versions'}). Click anything for details.</>}
        right={<div className="seg">{[["relations", "Ontology"], ["graph", "Graph"], ["diagram", "Data → concepts"]].map(([v, l]) => <button key={v} className={view === v ? 'on' : ''} onClick={() => setView(v)}>{l}</button>)}</div>} />
      <div className="summary">
        <span><b>{d.concepts.length}</b> business concepts</span>
        <span className={noEvals ? 'bad' : ''}><b>{noEvals}</b> asked about in production but not in eval set v{d.eval_set?.version}</span>
        {d.eval_set?.prod_run && !d.eval_set.prod_run.stale
          ? <span className={failing ? 'bad' : ''}><b>{failing}</b> get most of their eval-set questions wrong on {d.prod_alias}</span>
          : <span className="muted">correctness on {d.prod_alias}: run the eval set first</span>}
        <a href="#heatmap" className="small muted" style={{ marginLeft: 'auto' }}>Eval numbers from eval set v{d.eval_set?.version} on {d.prod_alias} · all metrics in Evaluation Results →</a>
      </div>
      <div className="split" style={{ gridTemplateColumns: `minmax(0, 1fr) 8px ${panelW}px` }}>
        <Card>
          {view === 'relations' ? <>
            <div className="row small" style={{ marginBottom: 8, gap: 6 }}><span className="muted">Concept:</span>
              <select value={relConcept || ''} onChange={(e) => { setLastConcept(e.target.value); setSel(e.target.value) }}>
                {d.concepts.map((c) => <option key={c.id} value={c.id}>{c.name}{c.prod_questions ? ` (${c.prod_questions})` : ''}</option>)}</select>
              <span className="muted">Typed relationships mined from the tool calls of the answers that asked about this concept.</span></div>
            <RelationsView key={relConcept} conceptId={relConcept} setSel={(x) => { if (!isAssetId(x)) setLastConcept(x); setSel(x) }} /></>
            : view === 'graph' ? <Graph d={d} sel={selected} setSel={setSel} /> : <Diagram d={d} sel={selected} setSel={setSel} />}
          {['graph', 'diagram'].includes(view) && unasked > 0 && <div className="small muted" style={{ marginTop: 8 }}>{unasked} more concepts aren't shown because nothing asked about them in this version. The Ontology view lists all of them.</div>}
          {['graph', 'diagram'].includes(view) && <div className="small muted" style={{ marginTop: 8 }}>A solid line means at least 30% of a concept's answers used that item; thicker = more answers. “Passed” counts eval answers involving the concept that were judged correct (score ≥ {d.pass_threshold}). Dashed lines are relationships declared in the ontology (amber = often confused).</div>}
        </Card>
        <div className="splitter" title="Drag to resize" onMouseDown={startDrag} onDoubleClick={() => savePanelW(PANEL_DEFAULT)} />
        <div className="card c360-wrap">
          {isAssetId(selected) ? <AssetPanel key={selected} id={selected} onSelect={setSel} />
            : <ConceptPanel key={selected} id={selected} onSelectAsset={setSel} />}
        </div>
      </div>
      <ProposedConcepts />
    </>
  )
}

