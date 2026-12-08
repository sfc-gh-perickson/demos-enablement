import { useEffect, useState } from 'react'
import { api, fmtTs, useApi, useJob } from '../api'

// One line, used on every page that shows eval numbers:
//   Eval set v3 · 26 questions · on V4_INSTRUCTIONS (production): 20 of 26 correct · run 18 Nov
// or, when production has no complete run of the current version, a button to run it.
export default function EvalSetBar({ onChange, showMetrics = false }) {
  const r = useApi('/eval-set')
  const [busy, setBusy] = useState(null)
  const [msg, setMsg] = useState(null)
  const d = r.data
  if (!d) return null
  const cur = d.current || {}
  const prod = (d.versions || []).find((v) => v.alias === d.prod_alias)
  const running = (d.running || []).find((x) => x.ALIAS === d.prod_alias && x.DATASET_VERSION === cur.version)
  const act = async (what) => {
    setBusy(what); setMsg(null)
    try {
      const res = await api(what === 'run' ? '/eval-set/run' : '/eval-set/refresh', { method: 'POST', body: {} })
      if (what === 'run') setMsg(res?.ok ? `Started ${res.run_name}. Results arrive in AI Observability when the run finishes; then press "Check for results".` : `Not started: ${res?.error}`)
      r.reload(); onChange?.()
    } catch (e) { setMsg(String(e)) } finally { setBusy(null) }
  }
  if (!cur.version) return <div className="evalbar"><div className="evalbar-main muted">No eval set yet for this agent.</div></div>
  const ok = prod && !prod.stale
  const bar = (
    <div className="evalbar" style={showMetrics && prod ? { marginBottom: 0, borderBottomLeftRadius: 0, borderBottomRightRadius: 0 } : undefined}>
      <div className="evalbar-main">
        <div className="evalbar-title">Eval set v{cur.version} <span className="muted">· {cur.questions} questions</span></div>
        <div className="evalbar-status">
          {ok ? <>On <b>{d.prod_alias}</b> (production):{' '}
            <span style={{ color: prod.correct / prod.questions < 0.6 ? 'var(--coral)' : undefined, fontWeight: 600 }}>{prod.correct} of {prod.questions} correct</span>
            <span className="muted"> · run {fmtTs(prod.started)}</span></>
            : <span className="bad-text">{prod ? `${d.prod_alias} (production) last ran v${prod.dataset_version}: ${prod.correct} of ${prod.questions} correct. v${cur.version} not run yet.`
              : `Not run on ${d.prod_alias} (production) yet.`}</span>}
          {running && <span className="muted"> · run started {fmtTs(running.STARTED_AT)}, waiting for results</span>}
        </div>
                {(d.other_runs || 0) > 0 && <div className="evalbar-note">{d.other_runs} older runs used other question sets and are not counted.</div>}
        {msg && <div className="evalbar-note">{msg}</div>}
      </div>
      <div className="evalbar-actions">
        {!ok && !running && <button className="btn primary" disabled={!!busy} onClick={() => act('run')}>{busy === 'run' ? 'Starting…' : `Run v${cur.version} on production`}</button>}
        <button className="btn" disabled={!!busy} onClick={() => act('refresh')} title="Link finished eval runs to the eval set, then score them with the judges">{busy === 'refresh' ? 'Checking…' : 'Check for results'}</button>
      </div>
    </div>
  )
  if (!showMetrics || !prod) return bar
  return <>{bar}<RunMetrics run={prod} threshold={d.threshold} onDone={() => { r.reload(); onChange?.() }} /></>
}

const pct = (m) => (m.scored ? m.passed / m.scored : null)
const tone = (v) => (v == null ? '' : v < 0.6 ? 'bad' : v < 0.8 ? 'warn' : 'good')

function Tile({ m }) {
  const v = pct(m)
  return (
    <div className={`mtile ${tone(v)}`} title={`${m.metric}${m.version ? ` v${m.version}` : ''}: ${m.passed} of ${m.scored} scored at or above the pass threshold`}>
      <div className="mtile-label">{m.label}{m.version ? <span className="mtile-ver">v{m.version}</span> : null}</div>
      <div className="mtile-big">{m.passed}<span className="mtile-of"> / {m.scored}</span></div>
      <div className="mtile-bar"><span style={{ width: `${Math.round((v || 0) * 100)}%` }} /></div>
      <div className="mtile-sub">{v != null ? `${Math.round(v * 100)}% passed` : 'not scored'} · avg {m.avg != null ? m.avg.toFixed(2) : '–'}</div>
    </div>
  )
}

// Every metric scored on the production run, one tile each (no composite): Cortex built-ins, then the flywheel judges,
// which score eval answers the same way they score production answers.
function RunMetrics({ run, threshold, onDone }) {
  const [jobId, setJobId] = useState(run.judging?.status === 'RUNNING' ? run.judging.job_id : null)
  const [err, setErr] = useState(null)
  const job = useJob(jobId)
  useEffect(() => { if (job && job.status !== 'RUNNING') { setJobId(null); onDone() } }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const builtin = run.metrics.filter((m) => m.kind === 'builtin')
  const judges = run.metrics.filter((m) => m.kind === 'judge')
  const missing = run.judges_missing || []
  const running = !!jobId
  const score = async () => {
    setErr(null)
    try { const j = await api('/eval-set/judge', { method: 'POST', body: { alias: run.alias } }); if (j.job_id) setJobId(j.job_id) } catch (e) { setErr(String(e)) }
  }
  return (
    <div className="mcard">
      {threshold != null && <div className="mcard-thr">
        <b>Passed</b> = score ≥ <b>{threshold}</b> on every metric (this agent's <code>correct_threshold</code> setting).
        Judges score in four bands (0, 0.33, 0.67, 1), so a judge's “mostly right” (0.67) {0.67 >= threshold ? <b>counts as passed</b> : <b>counts as failed</b>}; only {0.67 >= threshold ? '0.67 and 1' : '1'} pass.
      </div>}
      <div className="mcard-sec">
        <div className="mcard-head"><b>Cortex Agent Evaluations</b><span className="muted"> · built-in metrics, against the expected answer</span></div>
        <div className="mtiles">{builtin.map((m) => <Tile key={m.metric} m={m} />)}</div>
      </div>
      <div className="mcard-sec">
        <div className="mcard-head row" style={{ justifyContent: 'space-between' }}>
          <span><b>Flywheel judges</b><span className="muted"> · newest version of each judge, the same ones that score production</span></span>
          {(missing.length > 0 || running) && <button className="btn sm" disabled={running} onClick={score}
            title={`Score this run's answers with: ${missing.join(', ')}`}>{running ? `Scoring ${job?.log?.slice(-1)[0]?.replace('scoring ', '') || '…'}` : `Score with ${missing.length} judge${missing.length === 1 ? '' : 's'}`}</button>}
        </div>
        {judges.length ? <div className="mtiles">{judges.map((m) => <Tile key={m.metric} m={m} />)}</div>
          : <div className="small muted">No judge has scored this run yet{running ? ' (scoring now, about a minute per judge)' : ''}.</div>}
        {err && <div className="small bad-text">{err}</div>}
        {job?.status === 'FAILED' && <div className="small bad-text">{job.error}</div>}
      </div>
    </div>
  )
}
