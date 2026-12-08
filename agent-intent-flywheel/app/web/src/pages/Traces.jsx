import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, Filter } from 'lucide-react'
import { fmtTs, num, short, useApi } from '../api'
import { AnswerView, ResultTable, VegaChart } from '../components/TraceData'
import { Card, ConceptPill, Drawer, Empty, Guard, Head } from '../components/ui'

export function TraceDrawer({ id, onClose, actions }) {
  return (
    <Drawer onClose={onClose}>
      {actions && <div className="drawer-actions">{actions}</div>}
      <TraceBody id={id} />
    </Drawer>)
}

// The full trace (answer with tables/charts, concepts, judge scores, every step); used in the drawer and inline.
export function TraceBody({ id }) {
  const r = useApi(`/traces/${encodeURIComponent(id)}`)
  return (
      <Guard res={r}>{(d) => {
        const t = d.trace
        const byCand = {}
        for (const c of d.concepts) (byCand[c.CANDIDATE_ID] = byCand[c.CANDIDATE_ID] || []).push(c)
        return (
          <>
            <h3>{t.SOURCE} · {t.ALIAS} · {t.VERSION_NAME} · {fmtTs(t.START_TS)} · {num(t.DURATION_MS)} ms · {num(t.TOTAL_TOKENS)} tokens</h3>
            <div className="msg user" style={{ marginTop: 10 }}>{t.QUESTION}</div>
            <div className="msg bot md" style={{ marginTop: 10 }}><AnswerView text={t.ANSWER} />
              {d.steps.filter((s) => s.CHART).map((s, i) => <VegaChart key={'c' + i} spec={s.CHART} />)}
            </div>
            {d.steps.some((s) => s.RESULT_TABLE) && (
              <Card title="Data returned by the tool calls" style={{ marginTop: 14 }}
                sub="Result sets of the SQL the agent ran (also shown under each step below).">
                {d.steps.filter((s) => s.RESULT_TABLE).map((s, i) => (
                  <div key={'r' + i} style={{ marginBottom: 12 }}>
                    <div className="small" style={{ fontWeight: 600, marginBottom: 4 }}>{s.TOOL_NAME || 'SQL'}{s.VERIFIED_QUERY_USED ? ' · verified query' : ''}</div>
                    <ResultTable t={s.RESULT_TABLE} maxRows={10} />
                  </div>))}
              </Card>)}
            <Card title={`Concepts in this trace (${new Set(d.concepts.map((c) => c.CONCEPT_ID)).size})`} sub={d.classified_by === 'eval_question'
                ? 'This answers an eval-set question, so it uses that question\'s classification: every run of the question counts the same way. Each intent extracted from the question and the concepts it resolved to.'
                : 'Each extracted intent candidate and the concepts it resolved to, across all three layers'} style={{ marginTop: 14 }}>
              {d.candidates.length ? d.candidates.map((c) => (
                <div key={c.CANDIDATE_ID} style={{ padding: '8px 0', borderBottom: '1px solid var(--line)' }}>
                  <div className="small"><b>{c.INTENT_TEXT}</b> <span className="muted">“{short(c.EVIDENCE_SPAN, 120)}”</span></div>
                  <div className="row" style={{ marginTop: 4 }}>{(byCand[c.CANDIDATE_ID] || []).map((m) => (
                    <span key={m.CONCEPT_ID} title={`${m.ROLE} · matched by ${String(m.METHOD || '').toLowerCase()}`}><ConceptPill id={m.CONCEPT_ID} layer={m.LAYER} name={m.NAME || m.CONCEPT_ID} /></span>))}
                    {!byCand[c.CANDIDATE_ID] && <span className="pill p-coral">unresolved → discovery pool</span>}</div>
                </div>)) : <Empty>Not resolved yet.</Empty>}
              {d.planted.length > 0 && <div className="small" style={{ marginTop: 8 }}>Planted (simulator truth): {d.planted.map((p) => (p.PLANTED_CONCEPTS || []).join(', ')).join(' | ')} · failure <b>{d.planted[0].PLANTED_FAILURE}</b></div>}
            </Card>
            {(d.concept_sources?.length > 0 || d.assets?.length > 0) && (
              <Card title="Business concepts and what answered them" style={{ marginTop: 14 }}
                sub="Asked = the question was about it. Used = the tool calls touched its governed definition.">
                <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{(d.concept_sources || []).map((c) => (
                  <span key={c.CONCEPT_ID} className="chip">{c.NAME || c.CONCEPT_ID} <span className="muted">· {c.SRC === 'ASKED' ? 'asked' : c.SRC === 'USED' ? 'used' : 'asked + used'}</span></span>))}</div>
                <table className="t plain small" style={{ marginTop: 10 }}>
                  <thead><tr><th>Data the tool calls used</th><th>Type</th><th>How</th></tr></thead>
                  <tbody>{(d.assets || []).map((x) => (
                    <tr key={x.ASSET_ID}><td>{x.ASSET_NAME}</td>
                      <td className="muted">{x.ASSET_TYPE === 'SV_MEMBER' ? (x.ASSET_KIND || 'member').toLowerCase() : x.ASSET_TYPE.toLowerCase().replace('_', ' ')}</td>
                      <td className="muted">{(Array.isArray(x.ROLES) ? x.ROLES : (() => { try { return JSON.parse(x.ROLES || '[]') } catch { return [] } })())
                        .map((r) => ({ measure: 'measured', filter: 'filtered by', group: 'broken down by', select: 'returned' }[r] || r)).join(', ')}</td></tr>))}</tbody>
                </table>
              </Card>)}
            <JudgeScoresCard judge={d.judge_scores} builtin={d.builtin_scores} />
            {(d.feedback.length > 0 || d.rephrases.length > 0) && (
              <div className="tr-fb small">
                {d.feedback.map((x, i) => <span key={'f' + i}>{x.POSITIVE ? '👍' : '👎'} {x.FEEDBACK_MESSAGE ? `“${short(x.FEEDBACK_MESSAGE, 160)}”` : 'no comment'} <span className="muted">{fmtTs(x.TS)}</span></span>)}
                {d.rephrases.map((x, i) => <span key={'r' + i}>Rephrased {x.GAP_SEC}s later: “{short(x.REPHRASE_QUESTION, 140)}”</span>)}
              </div>)}
            <Card title="Steps" style={{ marginTop: 14 }}>
              {d.steps.map((s, i) => (
                <div key={i} className="tcard tr-step" style={{ marginBottom: 8 }}>
                  <div className="k">{s.STEP_KIND}{s.STEP_NUMBER != null ? ` #${s.STEP_NUMBER}` : ''} {s.TOOL_NAME ? `· ${s.TOOL_NAME}` : ''} · {s.STATUS || ''} · {num(s.DURATION_MS)} ms</div>
                  {s.THINKING && <div className="small muted">{short(s.THINKING, 400)}</div>}
                  {s.SQL_TEXT && <details><summary className="small">SQL</summary><pre className="mono small tr-sql">{s.SQL_TEXT}</pre></details>}
                  {s.RESULT_TABLE && <details><summary className="small">Result ({num(s.RESULT_TABLE.num_rows)} rows)</summary><div className="tr-scroll"><ResultTable t={s.RESULT_TABLE} /></div></details>}
                  {s.CHART && <details open><summary className="small">Chart</summary><VegaChart spec={s.CHART} /></details>}
                  {s.SEARCH_QUERY && <div className="small">search: {s.SEARCH_QUERY}</div>}
                  {s.RESULT_TEXT && !s.RESULT_TABLE && <div className="small mono tr-wrap">{short(s.RESULT_TEXT, 500)}</div>}
                  {s.STATUS_DESCRIPTION && <div className="small" style={{ color: '#B03A6F' }}>{s.STATUS_DESCRIPTION}</div>}
                </div>))}
            </Card>
          </>
        )
      }}</Guard>
  )
}

// Load the latest traces once (500), then sort and filter in the table itself: one filter per column under the header.
const COLS = [
  { k: 'START_TS', label: 'time', kind: 'since' }, { k: 'ALIAS', label: 'alias', kind: 'pick' }, { k: 'SOURCE', label: 'source', kind: 'pick' },
  { k: 'QUESTION', label: 'question', kind: 'text' }, { k: 'CONCEPTS', label: 'concepts', kind: 'concept' },
  { k: 'DURATION_MS', label: 'ms', kind: 'min' }, { k: 'N_SQL_ERRORS', label: 'sql err', kind: 'err' }, { k: 'POSITIVE', label: 'fb', kind: 'fb' },
]
const EMPTY = {}
const isOn = (v) => (Array.isArray(v) ? v.length > 0 : v != null && v !== '')

// Compact multi-select for a column filter: "all", the one choice, or "N selected"; searchable checkbox list.
function MultiPick({ options, value = [], onChange, label = (o) => o, noun = 'selected' }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const ref = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const close = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])
  const shown = options.filter((o) => !q || String(label(o)).toLowerCase().includes(q.toLowerCase()))
  const toggle = (o) => onChange(value.includes(o) ? value.filter((x) => x !== o) : [...value, o])
  const text = !value.length ? 'all' : value.length === 1 ? label(value[0]) : `${value.length} ${noun}`
  return (
    <div className="tx-mp" ref={ref}>
      <button className={`tx-ctl ${value.length ? 'on' : ''}`} onClick={() => setOpen(!open)}><span>{text}</span><ChevronDown size={12} /></button>
      {open && <div className="tx-pop">
        {options.length > 8 && <input autoFocus placeholder="search…" value={q} onChange={(e) => setQ(e.target.value)} />}
        <div className="tx-opts">{shown.map((o) => (
          <button key={o} className={`tx-opt ${value.includes(o) ? 'on' : ''}`} onClick={() => toggle(o)}>
            <span className="tx-box">{value.includes(o) && <Check size={11} />}</span><span className="tx-ol">{label(o)}</span></button>))}
          {!shown.length && <div className="small muted" style={{ padding: 6 }}>No match.</div>}
        </div>
        {value.length > 0 && <button className="linkish small" style={{ padding: '6px 4px 0' }} onClick={() => onChange([])}>clear</button>}
      </div>}
    </div>
  )
}

export default function Traces() {
  const [scope, setScope] = useState('prod')     // prod alias only, or every version
  const r = useApi(`/traces?limit=500&versions=${scope}`)
  const [open, setOpen] = useState(null)
  const [flt, setFlt] = useState(EMPTY)
  const [sort, setSort] = useState({ k: 'START_TS', dir: 'desc' })
  const set = (k, v) => setFlt((x) => ({ ...x, [k]: v }))
  const rows0 = r.data?.traces || []
  const options = (k) => [...new Set(rows0.flatMap((x) => (k === 'CONCEPTS' ? x.CONCEPTS || [] : [x[k]])).filter((v) => v != null && v !== ''))].sort()
  const keep = (x) => COLS.every(({ k, kind }) => {
    const v = flt[k]
    if (!isOn(v)) return true
    if (kind === 'text') return String(x[k] || '').toLowerCase().includes(v.toLowerCase())
    if (kind === 'pick') return v.includes(x[k])
    if (kind === 'concept') return v.every((c) => (x.CONCEPTS || []).includes(c))  // traces about all the picked concepts
    if (kind === 'since') return String(x[k]) >= v
    if (kind === 'min') return (x[k] || 0) >= Number(v)
    if (kind === 'err') return v === 'yes' ? (x[k] || 0) > 0 : !(x[k] > 0)
    if (kind === 'fb') return v === 'none' ? x[k] == null : v === 'up' ? x[k] === true : x[k] === false
    return true
  })
  const val = (x, k) => (k === 'CONCEPTS' ? (x.CONCEPTS || []).length : k === 'POSITIVE' ? (x[k] == null ? null : x[k] ? 1 : 0) : x[k])
  const rows = rows0.filter(keep).sort((a, b) => {
    const p = val(a, sort.k), q = val(b, sort.k)
    if (p == null && q == null) return 0
    if (p == null) return 1
    if (q == null) return -1
    const c = typeof p === 'string' ? p.localeCompare(q) : p - q
    return sort.dir === 'asc' ? c : -c
  })
  const nf = Object.values(flt).filter(isOn).length
  const conceptName = (o) => o.replace(/^[a-z_]+\./, '').replace(/_/g, ' ')
  const filterCell = ({ k, kind }) => {
    const v = flt[k] ?? ''
    const sel = (opts) => <select className={`tx-ctl ${v ? 'on' : ''}`} value={v} onChange={(e) => set(k, e.target.value)}><option value="">all</option>{opts}</select>
    if (kind === 'text') return <input className={`tx-ctl ${v ? 'on' : ''}`} placeholder="contains…" value={v} onChange={(e) => set(k, e.target.value)} />
    if (kind === 'pick') return <MultiPick options={options(k)} value={flt[k] || []} onChange={(x) => set(k, x)} />
    if (kind === 'concept') return <MultiPick options={options('CONCEPTS')} value={flt[k] || []} onChange={(x) => set(k, x)} label={conceptName} noun="concepts (all)" />
    if (kind === 'since') return <input className={`tx-ctl ${v ? 'on' : ''}`} type="date" value={v} onChange={(e) => set(k, e.target.value)} title="on or after" />
    if (kind === 'min') return <input className={`tx-ctl ${v ? 'on' : ''}`} type="number" min={0} placeholder="≥ ms" value={v} onChange={(e) => set(k, e.target.value)} />
    if (kind === 'err') return sel(<><option value="yes">with errors</option><option value="no">none</option></>)
    if (kind === 'fb') return sel(<><option value="up">👍</option><option value="down">👎</option><option value="none">none</option></>)
    return null
  }
  const cell = (x, k) => {
    if (k === 'START_TS') return fmtTs(x.START_TS)
    if (k === 'QUESTION') return short(x.QUESTION, 120)
    if (k === 'CONCEPTS') return <div className="row" style={{ gap: 4 }}>{(x.CONCEPTS || []).slice(0, 6).map((c) => <ConceptPill key={c} id={c} />)}</div>
    if (k === 'DURATION_MS') return num(x.DURATION_MS)
    if (k === 'POSITIVE') return x.POSITIVE == null ? '' : x.POSITIVE ? '👍' : '👎'
    return x[k] ?? ''
  }
  return (
    <>
      <Head title="Trace explorer" sub="Every agent answer, straight from AI_OBSERVABILITY_EVENTS. Sort by any column and filter under the headers; open a trace for its concepts, judge scores and full step trace." />
      <Guard res={r}>{() => (
        <Card>
          <div className="row tx-bar">
            <div className="seg lab-seg"><button className={scope === 'prod' ? 'on' : ''} onClick={() => setScope('prod')}>Production version</button>
              <button className={scope === 'all' ? 'on' : ''} onClick={() => setScope('all')}>All versions</button></div>
            <span className="small muted">{rows.length} of {rows0.length} traces{rows0.length >= 500 ? ' (latest 500)' : ''}</span>
            {nf > 0 && <button className="linkish small" onClick={() => setFlt(EMPTY)}>clear {nf} filter{nf === 1 ? '' : 's'}</button>}
          </div>
          <div className="tx-wrap">
            <table className="t tx">
              <thead>
                <tr>{COLS.map((c) => (
                  <th key={c.k} onClick={() => setSort({ k: c.k, dir: sort.k === c.k && sort.dir === 'desc' ? 'asc' : 'desc' })}>
                    {c.label}{sort.k === c.k ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}{isOn(flt[c.k]) && <Filter size={11} className="tx-fi" />}</th>))}</tr>
                <tr className="tx-f">{COLS.map((c) => <th key={c.k}>{filterCell(c)}</th>)}</tr>
              </thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={x.REQUEST_ID} onClick={() => setOpen(x.REQUEST_ID)} style={{ cursor: 'pointer' }}>
                    {COLS.map((c) => <td key={c.k}>{cell(x, c.k)}</td>)}</tr>))}
                {!rows.length && <tr><td colSpan={COLS.length}><Empty>{nf ? 'No trace matches these filters.' : 'No traces yet.'}</Empty></td></tr>}
              </tbody>
            </table>
          </div>
        </Card>
      )}</Guard>
      {open && <TraceDrawer id={open} onClose={() => setOpen(null)} />}
    </>
  )
}

// Every metric scored on this trace: score, which judge (or built-in), and the full reasoning, newest judge versions.
function JudgeScoresCard({ judge, builtin }) {
  const rows = [...builtin.map((s) => ({ metric: s.METRIC_NAME, score: s.SCORE, why: s.EXPLANATION, src: 'built-in' })),
    ...judge.map((s) => ({ metric: s.METRIC, score: s.SCORE, why: s.REASON, src: (s.JUDGE_VERSION_ID || '').split('@')[1] || 'judge' }))]
  return (
    <Card title="Judge scores" style={{ marginTop: 14 }} sub="Built-in Cortex metrics first, then the flywheel judges, each with its reasoning">
      {rows.length ? rows.map((x, i) => (
        <div key={i} className="tr-judge">
          <span className={`judge ${x.score == null ? '' : x.score < 0.5 ? 'bad' : x.score < 0.9 ? 'mid' : 'ok'}`}>{x.score == null ? '–' : Number(x.score).toFixed(2).replace(/\.00$/, '')}</span>
          <div className="tr-jbody">
            <div><b>{String(x.metric).replace(/_/g, ' ')}</b> <span className="muted small">{x.src}</span></div>
            {x.why && <div className="small tr-why">{x.why}</div>}
          </div>
        </div>)) : <Empty>Not scored yet.</Empty>}
    </Card>
  )
}
