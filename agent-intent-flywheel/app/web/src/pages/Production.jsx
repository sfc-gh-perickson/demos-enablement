import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { num, short, useApi } from '../api'
import { JudgeScores } from '../components/ConceptPanel'
import { Card, Empty, Guard, Head, Kpi, useSort } from '../components/ui'
import { TraceDrawer } from './Traces'

// Step 5 of the story: are we answering production traffic well? Reference-free judges score every production answer
// without an expected answer; "good" = score >= the same threshold the eval set uses. Bad answers on concepts the eval
// set barely covers go to Configure Evaluation as candidate eval questions.
const scoresOf = (r) => Object.fromEntries(Object.entries(r.JUDGES || {}).map(([k, v]) => [k, v.score]))
const frac = (a, b) => (b ? `${a} of ${b}` : '–')

const PALETTE = ['#29B5E8', '#11567F', '#7254A3', '#D45B90', '#FF9F36', '#FF9F36', '#29B5E8', '#71D3DC', '#0E4A6E', '#B03A6F', '#94a3b8']
const rate = (x) => (x.judged ? x.correct / x.judged : null)

// Top slices plus "other", coloured once so the donut and the table agree.
function slices(rows0, key, n = 10) {
  const rows = [...rows0].sort((a, b) => b.questions - a.questions)
  const top = rows.slice(0, n).map((x, i) => ({ ...x, id: x[key], color: PALETTE[i] }))
  const rest = rows.slice(n)
  if (rest.length) top.push({ id: '_other', name: `${rest.length} more`, questions: rest.reduce((t, x) => t + x.questions, 0),
    judged: rest.reduce((t, x) => t + x.judged, 0), correct: rest.reduce((t, x) => t + x.correct, 0), color: PALETTE[10], other: true })
  return top
}

function Donut({ data, total, label, onPick }) {
  return (
    <div className="pd-donut">
      <ResponsiveContainer width="100%" height={230}>
        <PieChart>
          <Pie data={data} dataKey="questions" nameKey="name" innerRadius={62} outerRadius={100} paddingAngle={1} isAnimationActive={false}
            onClick={(x) => !x.other && onPick(x)} cursor="pointer">
            {data.map((x) => <Cell key={x.id} fill={x.color} stroke="#fff" />)}
          </Pie>
          <Tooltip formatter={(v, n, p) => [`${v} questions · ${p.payload.judged ? `${Math.round(100 * rate(p.payload))}% judged correct` : 'not judged'}`, n]} />
        </PieChart>
      </ResponsiveContainer>
      <div className="pd-center"><div className="n">{num(total)}</div><div className="small muted">{label}</div></div>
    </div>
  )
}

function Bar2({ v, max, tone }) {
  return <div className="pd-bar"><div style={{ width: `${max ? (100 * v) / max : 0}%`, background: tone }} /></div>
}

export default function Production() {
  const r = useApi('/production')
  const conf = useApi('/judges/confidence')
  const [pick, setPick] = useState(null)          // {concept} | {persona}
  const { by, Th } = useSort('questions')
  const conceptVal = (c, k) => (k === 'name' ? c.name : k === 'rate' ? (c.judged ? rate(c) : null) : c[k])
  return (
    <>
      <Head title="Production" sub="What production asks about and how well the agent answers it. Reference-free judges score every answer, no expected answer needed; badly answered questions on concepts the eval set barely covers go to Configure Evaluation as candidate eval questions." />
      <Guard res={r}>{(d) => {
        const evalMode = d.scope && d.scope.scope !== 'all'
        const cs = slices(d.by_concept, 'concept_id')
        const ps = slices(d.by_persona, 'persona_id', 8)
        const colorOf = Object.fromEntries(cs.map((x) => [x.id, x.color]))
        const maxQ = Math.max(1, ...d.by_concept.map((c) => c.questions))
        const askedTotal = d.by_concept.reduce((t, c) => t + c.questions, 0)
        return (
        <>
          {evalMode && <div className="scope-banner small">Showing <b>eval-set run traces</b> across every variant, because production is excluded
            (sidebar: Traces analysed). Each eval question appears once per run that answered it.</div>}
          <div className="grid g4">
            <Kpi label={evalMode ? 'Eval-run answers' : `Production questions (${d.prod_alias})`} value={num(d.total.questions)} delta={`${num(d.total.judged)} judged`} />
            <Kpi label="Judged correct" value={d.total.judged ? `${Math.round((100 * d.total.correct) / d.total.judged)}%` : '–'} delta={`${frac(d.total.correct, d.total.judged)} · score ≥ ${d.threshold}`} />
            <Kpi label="Judged not correct" value={num(d.total.judged - d.total.correct)} tone={d.total.judged - d.total.correct ? 'coral' : undefined} />
            <Kpi label="To review" value={num(d.to_review)} delta={<a href="#review">open Configure Evaluation →</a>} tone={d.to_review ? 'coral' : undefined} />
          </div>

          <Card title={evalMode ? 'What the eval set asks about' : 'What production asks about'} style={{ marginTop: 16 }}
            sub={`Share of production questions by business concept (a question can touch several). Bars: questions asked, and the share judged correct. Red = answered badly and at most ${d.under_tested_max} eval-set v${d.eval_version ?? '–'} questions test it. Click a slice or row for the questions.`}>
            <div className="pd-split">
              <div>
                <Donut data={cs} total={askedTotal} label="concept mentions" onPick={(x) => setPick({ concept: x.id, title: x.name })} />
              </div>
              <table className="t plain small pd-table">
                <thead><tr><Th k="name">Concept</Th><Th k="questions">Asked</Th><Th k="rate">Judged correct</Th>
                  <Th k="eval_questions" style={{ textAlign: 'right' }}>In eval set</Th></tr></thead>
                <tbody>{by(d.by_concept, conceptVal).map((c) => {
                  const bad = c.judged - c.correct
                  const rr = rate(c)
                  return (
                    <tr key={c.concept_id} className="clickable" onClick={() => setPick({ concept: c.concept_id, title: c.name })}>
                      <td><span className="pd-dot" style={{ background: colorOf[c.concept_id] || PALETTE[10] }} />{c.name}</td>
                      <td style={{ width: '24%' }}><div className="row" style={{ gap: 6 }}><Bar2 v={c.questions} max={maxQ} tone="#94a3b8" /><span>{c.questions}</span></div></td>
                      <td style={{ width: '28%' }}>{c.judged ? <div className="row" style={{ gap: 6 }}><Bar2 v={rr} max={1} tone={rr >= 0.7 ? '#29B5E8' : rr >= 0.5 ? '#FF9F36' : '#D45B90'} />
                        <span className={bad ? 'bad-text' : ''}>{Math.round(100 * rr)}% <span className="muted">{c.correct}/{c.judged}</span></span></div> : <span className="muted">not judged</span>}</td>
                      <td style={{ textAlign: 'right' }} className={bad && c.under_tested ? 'bad-text' : ''}>{c.eval_questions}{bad && c.under_tested ? ' · under-tested' : ''}</td></tr>)
                })}</tbody>
              </table>
            </div>
          </Card>
          {pick && <Questions pick={pick} labels={d.labels} onClose={() => setPick(null)} />}

          <div className="grid g2" style={{ marginTop: 16 }}>
            <Card title="Who asks" sub="Production questions by persona (known or inferred), with the share judged correct">
              <div className="pd-split narrow">
                <Donut data={ps} total={d.total.questions} label="questions" onPick={(x) => setPick({ persona: x.id, title: x.name })} />
                <div>{ps.map((p) => (
                  <div key={p.id} className={`pd-leg ${p.other ? '' : 'clickable'}`} onClick={() => !p.other && setPick({ persona: p.id, title: p.name })}>
                    <span className="pd-dot" style={{ background: p.color }} /><span className="nm">{p.name}</span>
                    <span className="muted">{p.questions}</span>
                    <span className={p.judged && p.correct < p.judged ? 'bad-text' : 'ok-text'}>{p.judged ? `${Math.round(100 * rate(p))}%` : '–'}</span></div>))}</div>
              </div>
            </Card>
            <Card title="Over time" sub="Production answers per day, judged correct vs not">
              {d.by_day.length ? (
                <ResponsiveContainer width="100%" height={230}>
                  <BarChart data={d.by_day.map((x) => ({ day: x.day, correct: x.correct, 'not correct': x.judged - x.correct, 'not judged': x.questions - x.judged }))}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#eef1f5" /><XAxis dataKey="day" fontSize={11} /><YAxis fontSize={11} allowDecimals={false} /><Tooltip /><Legend />
                    <Bar dataKey="correct" stackId="a" fill="#29B5E8" isAnimationActive={false} maxBarSize={60} /><Bar dataKey="not correct" stackId="a" fill="#D45B90" isAnimationActive={false} maxBarSize={60} /><Bar dataKey="not judged" stackId="a" fill="#cbd5e1" isAnimationActive={false} maxBarSize={60} />
                  </BarChart>
                </ResponsiveContainer>) : <Empty>No production traffic yet.</Empty>}
            </Card>
          </div>

          <Card title="By judge" style={{ marginTop: 16 }} sub={`Share of production answers each judge scored ≥ ${d.threshold}. Under each bar: the same rate corrected for how often that judge disagrees with your labels and the ground truth, with a 95% range. Trusted = calibrated and frozen on the Judges page.`}>
            <div className="pd-judges">{d.by_judge.map((j) => {
              const v = j.scored ? j.good / j.scored : null
              return (
                <div key={j.metric} className="pd-judge">
                  <div className="row" style={{ justifyContent: 'space-between' }}><b>{j.label}</b>
                    <span className="small">{j.trusted ? <span className="ok-text">trusted</span> : <span className="muted">{j.kappa != null ? `not trusted yet · κ ${num(j.kappa, 2)}` : 'not measured'}</span>}</span></div>
                  <div className="row" style={{ gap: 8, marginTop: 4 }}><Bar2 v={v || 0} max={1} tone={v == null ? '#cbd5e1' : v >= 0.7 ? '#29B5E8' : v >= 0.5 ? '#FF9F36' : '#D45B90'} />
                    <span className="small">{v == null ? '–' : `${Math.round(100 * v)}%`} <span className="muted">{frac(j.good, j.scored)}</span></span></div>
                  {(() => {
                    const c = conf.data?.judges?.[j.metric]
                    if (!c || c.n < 5) return <div className="small muted" style={{ marginTop: 3 }}>No error-rate estimate yet: {c?.n ?? 0} labelled traces.</div>
                    if (c.corrected == null) return <div className="small muted" style={{ marginTop: 3 }}>Can't correct for its error rate yet ({c.n} labels); when it says pass it's right {c.ppv == null ? '–' : `${Math.round(100 * c.ppv)}%`} of the time.</div>
                    return <div className="small muted" style={{ marginTop: 3 }}>Corrected for its error rate: <b style={{ color: 'var(--ink)' }}>{Math.round(100 * c.corrected)}%</b>
                      {c.corrected_ci ? `, likely ${Math.round(100 * c.corrected_ci[0])}–${Math.round(100 * c.corrected_ci[1])}%` : ''} · {c.n} labels</div>
                  })()}
                </div>)
            })}</div>
          </Card>
        </>)
      }}</Guard>
    </>
  )
}

function Questions({ pick, labels, onClose }) {
  const qp = pick.concept ? `concept=${encodeURIComponent(pick.concept)}` : `persona=${encodeURIComponent(pick.persona)}`
  const r = useApi(`/production/questions?${qp}`)
  const [open, setOpen] = useState(null)
  const [order, setOrder] = useState('worst')
  const corr = (x) => x.JUDGES?.answer_correctness_rf?.score
  const sorted = (rows) => {
    const ts = (x) => String(x.START_TS)
    const f = { worst: (a, b) => (corr(a) ?? 2) - (corr(b) ?? 2), best: (a, b) => (corr(b) ?? -1) - (corr(a) ?? -1),
      newest: (a, b) => ts(b).localeCompare(ts(a)), oldest: (a, b) => ts(a).localeCompare(ts(b)),
      persona: (a, b) => (a.PERSONA || '~').localeCompare(b.PERSONA || '~') }[order]
    return [...rows].sort(f)
  }
  return (
    <Card title={`Questions: ${pick.title}`} sub="Click a question to open the full trace." style={{ marginTop: 16 }}
      right={<div className="row" style={{ gap: 6 }}>
        <select value={order} onChange={(e) => setOrder(e.target.value)} aria-label="Sort questions">
          <option value="worst">Least correct first</option><option value="best">Most correct first</option>
          <option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="persona">By persona</option></select>
        <button className="btn" onClick={onClose}>Close</button></div>}>
      <Guard res={r}>{(d) => (d.rows.length ? sorted(d.rows).map((x) => {
        const c = x.JUDGES?.answer_correctness_rf
        return (
          <div key={x.REQUEST_ID} className="pm-q">
            <button className="linkish" onClick={() => setOpen(x.REQUEST_ID)}>{short(x.QUESTION, 200)}</button>
            <div className="small muted">{x.PERSONA || 'unknown persona'} · {String(x.START_TS).slice(0, 16).replace('T', ' ')}</div>
            <div style={{ marginTop: 3 }}><JudgeScores scores={scoresOf(x)} labels={labels} /></div>
            {c && c.score < d.threshold && <div className="small muted" style={{ marginTop: 3 }}>Correctness judge: {c.reason}</div>}
          </div>)
      }) : <Empty>No questions.</Empty>)}</Guard>
      {open && <TraceDrawer id={open} onClose={() => setOpen(null)} />}
    </Card>
  )
}
