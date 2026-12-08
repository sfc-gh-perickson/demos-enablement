import { useEffect, useState } from 'react'
import { api, fmtTs, num, short, useApi, useJob } from '../api'
import { Card, Empty, Guard } from './ui'
import { TraceBody } from '../pages/Traces'
import { AnswerView, ResultTable } from './TraceData'
import { Band, kappaWords } from '../pages/Judges'

// Calibration: read the full trace, label every reference-free judge on it (0 / 0.33 / 0.67 / 1), move to the next.
// Labels go to CAL_LABELS (ADD_HUMAN_LABEL); "Calibrate" compares the active judge with them (CALIBRATE).
const BANDS = [0, 0.33, 0.67, 1]
const BAND_HINT = { 0: 'wrong', 0.33: 'major gap', 0.67: 'minor gap', 1: 'fully right' }

export default function Calibration() {
  const [source, setSource] = useState('')
  const queue = useApi(`/calibration/queue${source ? `?source=${source}` : ''}`)
  const judges = useApi('/judges')
  const [id, setId] = useState(null)
  const [msg, setMsg] = useState(null)
  const [cal, setCal] = useState(null)
  const rows = queue.data || []
  useEffect(() => { if (!id && rows.length) setId(rows[0].REQUEST_ID) }, [rows.length]) // eslint-disable-line react-hooks/exhaustive-deps
  const next = () => {
    const i = rows.findIndex((x) => x.REQUEST_ID === id)
    const n = rows.slice(i + 1).find((x) => x.LABELED < x.JUDGED) || rows.find((x) => x.LABELED < x.JUDGED && x.REQUEST_ID !== id)
    if (n) setId(n.REQUEST_ID)
  }
  async function calibrate(metric) {
    setCal(metric || 'all'); setMsg(null)
    try {
      const x = await api(`/review/calibrate${metric ? `?metric=${metric}` : ''}`, { method: 'POST' })
      setMsg(Object.entries(x.result || {}).map(([k, v]) => `${k}: ${v.verdict}`).join(' · ') || 'No judges to calibrate.')
      judges.reload()
    } catch (e) { setMsg(String(e)) }
    setCal(null)
  }
  return (
    <>
      <Card title="Judge calibration" sub="Each judge is compared with your labels on held-out traces. It freezes once it agrees well enough; only frozen judges drive escalation."
        right={<button className="btn" disabled={!!cal} onClick={() => calibrate(null)} title="Recompute agreement for every judge from the scores and labels already there (no new judge calls)">{cal === 'all' ? 'Recomputing…' : 'Recompute all'}</button>}>
        <Guard res={judges}>{(d) => (
          <table className="t plain small">
            <thead><tr><th>Judge</th><th>In use</th><th>Ground truth</th><th>Your labels</th><th>Held out</th><th>κ (need {d.gate?.freeze_kappa ?? 0.6})</th>
              <th>Same band (need {Math.round((d.gate?.freeze_band_agreement ?? 0.8) * 100)}%)</th><th>MAE</th><th title="Average of (judge score − label)">Bias</th><th>Verdict</th><th /></tr></thead>
            <tbody>{d.judges.filter((j) => j.ENABLED).map((j) => <CalRow key={j.METRIC} j={j} builtins={d.builtins} onDone={judges.reload} />)}</tbody>
          </table>)}</Guard>
        {msg && <div className="small" style={{ marginTop: 6 }}>{msg}</div>}
      </Card>

      <div className="cal-grid" style={{ marginTop: 16 }}>
        <Card title="Traces to label" sub="Fewest labels first, then the scores the judges were least sure about">
          <span className="seg" style={{ display: 'inline-flex', marginBottom: 8 }}>{[['', 'all'], ['PROD', 'production'], ['EVAL', 'eval runs']].map(([k, l]) => <button key={k} className={source === k ? 'on' : ''} onClick={() => setSource(k)}>{l}</button>)}</span>
          <Guard res={queue}>{() => (rows.length ? rows.map((x) => (
            <button key={x.REQUEST_ID} className={`jd-item ${id === x.REQUEST_ID ? 'on' : ''}`} onClick={() => setId(x.REQUEST_ID)}>
              <div className="small">{short(x.QUESTION, 110)}</div>
              <div className="small muted">{x.SOURCE.toLowerCase()} · {x.ALIAS} · {fmtTs(x.START_TS)} ·{' '}
                <span className={x.LABELED >= x.JUDGED ? 'ok-text' : ''}>{x.LABELED} of {x.JUDGED} labeled</span></div>
            </button>)) : <Empty>No judged traces yet. Score traces on the Judges page first.</Empty>)}</Guard>
        </Card>
        <div className="cal-trace">{id ? <Compare key={id} id={id} /> : <Empty>Pick a trace.</Empty>}</div>
        {id && <LabelPanel key={id} id={id} onSaved={() => { queue.reload(); judges.reload(); next() }} />}
      </div>
    </>
  )
}

function CalRow({ j, builtins, onDone }) {
  const [jobId, setJobId] = useState(null)
  const [err, setErr] = useState(null)
  const job = useJob(jobId)
  useEffect(() => { if (job && job.status !== 'RUNNING') onDone() }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const c = j.ACTIVE?.CALIBRATION || {}
  const gt = builtins.find((b) => b.metric === j.CALIBRATES_TO)
  const running = job?.status === 'RUNNING'
  const go = async () => {
    setErr(null)
    try { setJobId((await api(`/judges/${j.METRIC}/calibrate`, { method: 'POST', body: { max_traces: 60 } })).job_id) } catch (e) { setErr(String(e)) }
  }
  return (
    <tr><td><b>{j.LABEL}</b> <span className="muted">{j.METRIC}</span></td>
      <td>{j.ACTIVE?.JUDGE_VERSION_ID.split('@')[1]} · {(j.ACTIVE?.STATUS || '').toLowerCase()}</td>
      <td>{gt ? <>{gt.label} <span className="muted">· {num(gt.traces)} answers</span></> : <span className="muted">none</span>}</td>
      <td>{j.LABELS.HUMAN}</td><td>{c.n_holdout ?? '–'}</td>
      <td>{c.kappa != null ? <>{num(c.kappa, 2)} <span className="muted">{kappaWords(c.kappa)}</span></> : '–'}</td><td>{c.band_agreement != null ? `${Math.round(c.band_agreement * 100)}%` : '–'}</td>
      <td>{c.mae != null ? num(c.mae, 2) : '–'}</td>
      <td>{c.bias != null ? `${c.bias > 0.005 ? '+' : c.bias < -0.005 ? '−' : ''}${Math.abs(c.bias).toFixed(2)}` : '–'}</td>
      <td className="muted">{err || (job?.status === 'FAILED' ? job.error : c.kappa != null ? (c.pass ? 'frozen' : 'not frozen') : short(c.verdict, 70)) || 'not calibrated yet'}</td>
      <td><button className="btn" style={{ whiteSpace: 'nowrap' }} disabled={running || (!gt && !j.LABELS.HUMAN)} onClick={go}
        title={gt ? 'Scores up to 60 eval answers that have a ground-truth score, then compares' : 'Compares with your labels'}>
        {running ? (job.progress ? `${job.progress.scored} of ${job.progress.of}` : '…') : 'Measure'}</button></td></tr>)
}

function LabelPanel({ id, onSaved }) {
  const r = useApi(`/calibration/trace/${encodeURIComponent(id)}`)
  const [lab, setLab] = useState({})
  const [err, setErr] = useState(null)
  const [shown, setShown] = useState({})       // judge opinion stays hidden until you label (avoids anchoring)
  useEffect(() => {
    if (!r.data) return
    setLab(Object.fromEntries(r.data.metrics.filter((m) => m.human).map((m) => [m.metric, { score: Number(m.human.LABEL_SCORE), note: m.human.NOTE || '' }])))
  }, [r.data])
  const set = (m, k, v) => setLab((l) => ({ ...l, [m]: { ...l[m], [k]: v } }))
  // move to the next trace right away; the save finishes in the background and only a failure interrupts
  function save() {
    setErr(null)
    const labels = Object.entries(lab).filter(([, v]) => v.score != null).map(([metric, v]) => ({ metric, score: v.score, note: v.note || null }))
    api('/calibration/labels', { method: 'POST', body: { request_id: id, labels } })
      .catch((e) => window.alert(`Your labels for that trace were not saved: ${e.message || e}. Open it again to retry.`))
    onSaved()
  }
  const n = Object.values(lab).filter((v) => v.score != null).length
  return (
    <div className="cal-labels">
      <Guard res={r}>{(d) => (
        <Card title="Your labels" sub="Pick your own score for each judge; the judge's score and reason appear once you have."
          right={<button className="btn primary" style={{ whiteSpace: 'nowrap' }} disabled={!n} onClick={save}>{`Save ${n} & next`}</button>}>
          {d.metrics.map((m) => {
            const v = lab[m.metric] || {}
            const j = m.judge
            const agree = j && v.score != null ? Math.abs(Number(j.SCORE) - v.score) < 0.01 : null
            return (
              <div key={m.metric} className="cal-metric">
                <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
                  <div><b>{m.label}</b> <span className="small muted">{m.description}</span></div>
                </div>
                <div className="cal-bands">{BANDS.map((b) => (
                  <button key={b} className={`btn band b${String(b).replace('.', '')} ${v.score === b ? 'on' : ''}`} title={BAND_HINT[b]}
                    onClick={() => set(m.metric, 'score', v.score === b ? null : b)}>{b}</button>))}
                  <span className="small muted">{v.score != null ? BAND_HINT[v.score] : 'not labeled'}</span></div>
                {j && v.score == null && !shown[m.metric] ? <button className="linkish small muted" onClick={() => setShown({ ...shown, [m.metric]: true })}>Judge scored this; label it first or show the judge's score</button>
                  : j ? <div className={`small cal-judge ${agree === false ? 'disagree' : ''}`}>
                  Judge {j.JUDGE_VERSION_ID.split('@')[1]} said <Band v={j.SCORE} />{agree === true && <span className="ok-text"> · matches you</span>}
                  {agree === false && <span className="bad-text"> · differs from you</span>}<div className="muted">{j.REASON}</div></div>
                  : <div className="small muted">{m.applies_to === 'DATA' ? 'Not scored: this judge only scores traces with data calls.' : 'Not scored by the active version yet.'}</div>}
                {m.tier_a && <div className="small muted">Built-in eval score: {num(m.tier_a.LABEL_SCORE, 2)}</div>}
                <input className="cal-note" placeholder="why (optional; helps fix the rubric)" value={v.note || ''} onChange={(e) => set(m.metric, 'note', e.target.value)} />
              </div>)
          })}
          {err && <div className="small bad-text">{err}</div>}
        </Card>)}</Guard>
    </div>
  )
}


// What the labeler reads, broken out: the question, the agent's answer, the tools it used, and each SQL it ran with
// the data that came back, so the answer can be checked against the data.
function Compare({ id }) {
  const r = useApi(`/calibration/trace/${encodeURIComponent(id)}`)
  const [full, setFull] = useState(false)
  const [openSql, setOpenSql] = useState({})
  return (
    <Guard res={r}>{(d) => {
      const c = d.compare || {}
      const dataTools = (c.tools || []).filter((t) => t !== 'system_execute_sql')
      return (
        <div className="cmp">
          <div className="cmp-q">
            <div className="cmp-k">Question <span className="muted">· {String(c.source || '').toLowerCase() === 'eval' ? 'eval run' : 'production'} · {c.alias} · {fmtTs(c.start)}</span></div>
            <div className="cmp-qt">{c.question}</div>
          </div>

          <div className="cmp-h" style={{ marginTop: 10 }}>Agent answered</div>
          <div className="cmp-box md"><AnswerView text={c.answer} /></div>

          <div className="cmp-h" style={{ marginTop: 12 }}>Tools the agent used</div>
          <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{dataTools.length ? dataTools.map((t) => <span key={t} className="chip">{t}</span>)
            : <span className="small muted">no data tool</span>}
            {c.n_sql ? <span className="small muted">{c.n_sql} SQL quer{c.n_sql === 1 ? 'y' : 'ies'}{c.n_sql_errors ? `, ${c.n_sql_errors} failed` : ''}</span> : null}</div>

          <div className="cmp-h" style={{ marginTop: 14 }}>SQL the agent ran, and what it returned</div>
          {c.sql?.length ? c.sql.map((x, i) => (
            <div key={i} className="cmp-sql">
              <div className="row small" style={{ justifyContent: 'space-between' }}>
                <span><b>Query {i + 1}</b> <span className="muted">· {x.tool}{x.status && x.status !== 'SUCCESS' ? ` · ${x.status}` : ''}</span></span>
                <button className="linkish small muted" onClick={() => setOpenSql({ ...openSql, [i]: !openSql[i] })}>{openSql[i] ? 'Hide SQL' : 'Show SQL'}</button>
              </div>
              {openSql[i] && <pre className="mono small jd-pre">{x.sql}</pre>}
              {x.result ? <ResultTable t={x.result} maxRows={10} /> : <div className="small muted">No rows returned.</div>}
            </div>)) : <div className="small muted">The agent ran no SQL for this answer.</div>}

          <button className="linkish small muted" style={{ marginTop: 12 }} onClick={() => setFull(!full)}>{full ? 'Hide' : 'Show'} the full trace (every step, concepts, scores)</button>
          {full && <div style={{ marginTop: 8 }}><TraceBody id={id} /></div>}
        </div>
      )
    }}</Guard>
  )
}
