import { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, fmtTs, num, pct, useApi, useJob } from '../api'
import SimDistribution from '../components/SimDistribution'
import { Card, Guard, Head, Kpi, Status, Table } from '../components/ui'

export function Simulate({ onDone }) {
  const [n, setN] = useState(20)
  const [feedback, setFeedback] = useState(true)
  const [seed, setSeed] = useState('')
  const [dist, setDist] = useState(null)        // the Distribution panel's request body
  const [jobId, setJobId] = useState(null)
  const [err, setErr] = useState(null)
  const job = useJob(jobId, 3000)
  const hist = useApi('/simulate', [job?.status])
  const start = async () => {
    setErr(null)
    try { const j = await api('/simulate', { method: 'POST', body: { ...dist, n, feedback } }); setJobId(j.job_id) } catch (e) { setErr(String(e)) }
  }
  const running = job?.status === 'RUNNING'
  useEffect(() => { if (job && job.status !== 'RUNNING' && onDone) onDone() }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <Card title="Simulate traffic" sub="Questions written in each persona's voice about the agent's concepts, some with a known failure planted, sent to the agent like real users. Feedback posts once traces land."
      right={<div className="row">
        <label className="small row" style={{ gap: 4 }}>questions<input type="number" min={1} max={300} value={n} onChange={(e) => setN(Number(e.target.value))} style={{ width: 70 }} /></label>
        <label className="small row" style={{ gap: 4 }} title="Same seed + same distribution = the same batch">seed<input type="number" placeholder="random" value={seed} onChange={(e) => setSeed(e.target.value)} style={{ width: 80 }} /></label>
        <label className="small"><input type="checkbox" checked={feedback} onChange={(e) => setFeedback(e.target.checked)} /> feedback</label>
        <button className="btn primary" disabled={running} onClick={start}>{running ? 'Simulating…' : 'Simulate'}</button>
      </div>}>
      {err && <div className="small" style={{ color: 'var(--coral)' }}>{err}</div>}
      <SimDistribution n={n} seed={seed} onChange={setDist} />
      {job && (
        <div style={{ marginBottom: 10 }}>
          <div className="row small"><Status s={job.status} /> <b>{job.phase}</b>
            <span>sent {job.done}/{job.total ?? '?'}</span><span>errors {job.errors}</span>
            {job.expected != null && <span>matched {job.matched}/{job.expected}</span>}<span>feedback {job.feedback}</span>
            {job.split && <span className="mono">{JSON.stringify(job.split)}</span>}
          </div>
          {job.total ? <div className="bar" style={{ marginTop: 6 }}><div style={{ width: `${Math.min(100, (100 * (job.done + job.errors)) / job.total)}%`, background: 'var(--teal)' }} /></div> : null}
          {job.error && <div className="small" style={{ color: 'var(--coral)' }}>{job.error}</div>}
          <pre className="mono small" style={{ maxHeight: 120, overflow: 'auto', whiteSpace: 'pre-wrap' }}>{(job.log || []).slice(-8).join('\n')}</pre>
        </div>
      )}
      <Table rows={hist.data?.batches} cols={[
        { k: 'BATCH_ID', label: 'batch' }, { k: 'STARTED', f: (r) => fmtTs(r.STARTED) }, { k: 'TURNS' }, { k: 'DONE' },
        { k: 'MATCHED', label: 'traced' }, { k: 'FEEDBACK' }, { k: 'FAILURES', f: (r) => (r.FAILURES || []).join(', ') }]} />
    </Card>
  )
}

const OK = new Set(['DONE', 'SUCCEEDED', 'SUCCESS', 'OK', 'COMPLETED'])

// The pipeline that reads new traces. One status line; the bookmarks (watermarks) and run history are behind a toggle.
export function RunLoop({ onDone, watermarks = [], loops = [] }) {
  const [jobId, setJobId] = useState(null)
  const [open, setOpen] = useState(false)
  const job = useJob(jobId, 4000)
  const running = job?.status === 'RUNNING'
  const [starting, setStarting] = useState(false)
  const [startErr, setStartErr] = useState(null)
  const startLoop = async () => {
    setStarting(true); setStartErr(null)
    try { setJobId((await api('/loop', { method: 'POST', body: {} })).job_id) } catch (e) { setStartErr(String(e.message || e)) }
    setStarting(false)
  }
  const steps = Array.isArray(job?.result) ? job.result : (job?.result?.steps || null)
  useEffect(() => { if (job && job.status !== 'RUNNING' && onDone) onDone() }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const latest = Object.values(loops.reduce((m, r) => { const k = r.STEP; if (!m[k] || String(r.STARTED_AT) > String(m[k].STARTED_AT)) m[k] = r; return m }, {}))
  const failed = latest.filter((r) => r.STATUS && !OK.has(String(r.STATUS).toUpperCase()) && String(r.STATUS).toUpperCase() !== 'RUNNING')
  const lastRun = loops.reduce((m, r) => (!m || String(r.STARTED_AT) > String(m) ? r.STARTED_AT : m), null)
  const newest = watermarks.reduce((m, r) => (!m || String(r.LAST_TS) > String(m) ? r.LAST_TS : m), null)
  return (
    <Card title="Run the loop" style={{ marginTop: 16 }}
      sub="Reads new traces now instead of waiting for the scheduled task: find persona and concepts, judge the answers, mine new concepts, queue gaps for review."
      right={<button className="btn primary" disabled={running || starting} onClick={startLoop}>
        {running ? `Running${job?.step ? `: ${job.step}` : '…'}` : starting ? 'Starting…' : 'Run the loop now'}</button>}>
      <div className="small row" style={{ gap: 6, flexWrap: 'wrap' }}>
        {lastRun ? <>Last run {fmtTs(lastRun)} · {failed.length ? <span className="bad-text">{failed.length} step{failed.length === 1 ? '' : 's'} failed ({failed.map((r) => r.STEP).join(', ')})</span> : <span className="ok-text">all steps OK</span>}
          {newest && <span className="muted"> · newest trace processed {fmtTs(newest)}</span>}</> : <span className="muted">Not run yet.</span>}
        <button className="linkish small" onClick={() => setOpen(!open)}>{open ? 'hide pipeline details' : 'pipeline details'}</button>
      </div>
      {startErr && <div className="small bad-text" style={{ marginTop: 6 }}>{startErr}</div>}
      {job && <div className="small" style={{ marginTop: 10 }}>
        <div className="row" style={{ gap: 6 }}><Status s={job.status} />{job.error && <span className="bad-text">{job.error}</span>}</div>
        {steps ? <table className="t plain" style={{ marginTop: 6 }}><tbody>{steps.map((r, i) => (
          <tr key={i}><td>{r.step}</td><td className={r.error || !OK.has(String(r.status || 'OK').toUpperCase()) ? 'bad-text' : 'muted'}>
            {r.error ? String(r.error).slice(0, 200) : r.sec != null ? `${r.sec}s` : r.status}</td></tr>))}</tbody></table>
          : (job.log || []).slice(-4).map((l, i) => <div key={i} className="mono muted">{l}</div>)}
      </div>}
      {open && <div className="grid g2" style={{ marginTop: 12 }}>
        <div><div className="jd-lbl" style={{ marginTop: 0 }}>Where each step has read up to</div>
          <div className="small muted" style={{ marginBottom: 4 }}>The next run only processes traces newer than these.</div>
          <Table rows={watermarks} cols={[{ k: 'STEP', label: 'step' }, { k: 'LAST_TS', label: 'read up to', f: (r) => fmtTs(r.LAST_TS) }, { k: 'LAST_RUN', label: 'last ran', f: (r) => fmtTs(r.LAST_RUN) }, { k: 'ROWS_DONE', label: 'rows' }]} /></div>
        <div><div className="jd-lbl" style={{ marginTop: 0 }}>Recent runs</div>
          <div className="small muted" style={{ marginBottom: 4 }}>Each step of each loop run, newest first.</div>
          <Table rows={loops} cols={[{ k: 'STEP', label: 'step' }, { k: 'STARTED_AT', label: 'started', f: (r) => fmtTs(r.STARTED_AT) }, { k: 'STATUS', label: 'status', f: (r) => <Status s={r.STATUS} /> }]} /></div>
      </div>}
    </Card>
  )
}

// The agent the flywheel reads: its versions (aliases), tools, and the flywheel settings for it. Shown in a drawer.
export function AgentSetup() {
  const r = useApi('/context')
  return (
    <>
      <h2>Agent settings</h2>
      <div className="small muted" style={{ margin: '4px 0 12px' }}>Versions, tools and flywheel settings for the selected agent.</div>
      <Guard res={r}>{(d) => (
        <>
          <div className="jd-lbl" style={{ marginTop: 0 }}>Versions</div>
          <Table rows={d.versions} cols={[{ k: 'VERSION_NAME', label: 'version' }, { k: 'ALIAS' }, { k: 'IS_DEFAULT', label: 'default', f: (x) => (x.IS_DEFAULT ? 'yes' : '') }, { k: 'CREATED_ON', label: 'created', f: (x) => fmtTs(x.CREATED_ON) }, { k: 'COMMENT' }]} />
          <div className="jd-lbl">Tools</div>
          <Table rows={d.tools} cols={[{ k: 'VERSION_NAME', label: 'version' }, { k: 'TOOL_NAME', label: 'tool' }, { k: 'TOOL_TYPE', label: 'type' }, { k: 'RESOURCE_FQN', label: 'resource' }]} />
          <div className="jd-lbl">Settings</div>
          <Table rows={d.settings} cols={[{ k: 'KEY' }, { k: 'VALUE', f: (x) => (typeof x.VALUE === 'object' ? JSON.stringify(x.VALUE) : String(x.VALUE)) }, { k: 'NOTE' }]} />
        </>)}</Guard>
    </>
  )
}

export default function Overview({ overview }) {
  return (
    <>
      <Head title="Simulate" sub="Send realistic questions from each persona to the agent. The flywheel reads the new traces (who asked, which concepts, how the answers score) on its next loop; to run it now, use Run the loop at the bottom of this page." />
      <Guard res={overview}>{(d) => {
        const k = d.kpi || {}
        return (
          <>
            <div className="grid g6">
              {overview?.data?.scope && overview.data.scope.scope !== 'all'
                ? <Kpi label="Eval-set run traces" value={num(k.PROD_TRACES)} delta="production excluded" />
                : <Kpi label="Prod traces" value={num(k.PROD_TRACES)} delta={`${num(k.EVAL_TRACES)} eval`} />}
              <Kpi label="Mapped traces" value={num(k.MAPPED_TRACES)} delta={`${num(k.CONCEPT_LINKS_MAPPED)} trace→concept links`} />
              <Kpi label="Concepts" value={num(k.CONCEPTS)} delta={`${num(k.PENDING_PROPOSALS)} proposed`} />
              <Kpi label="Thumbs down" value={num(k.THUMBS_DOWN)} delta={`of ${num(k.FEEDBACK)} feedback · ${k.FEEDBACK ? pct(k.THUMBS_DOWN / k.FEEDBACK) : '—'}`} tone="coral" />
              <Kpi label="Rephrases" value={num(k.REPHRASES)} />
              <Kpi label="Eval datasets" value={num(k.DATASET_VERSIONS)} delta={`${num(k.PENDING_ESCALATIONS)} escalations · ${num(k.VARIANTS)} variants`} />
            </div>
            <div style={{ marginTop: 16 }}><Simulate onDone={overview.reload} /></div>
            <Card title="Traffic" sub="Traces per day, last 30 days: real production users, simulated questions, and eval runs" style={{ marginTop: 16 }}>
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={d.daily || []} barCategoryGap={2}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#eef1f5" vertical={false} />
                  <XAxis dataKey="DAY" fontSize={11} tickFormatter={(v) => String(v).slice(5)} interval="preserveStartEnd" />
                  <YAxis fontSize={11} allowDecimals={false} /><Tooltip /><Legend />
                  <Bar dataKey="PROD" name="Production" stackId="1" fill="#29B5E8" isAnimationActive={false} />
                  <Bar dataKey="SIM" name="Simulated" stackId="1" fill="#7cc8bf" isAnimationActive={false} />
                  <Bar dataKey="EVAL" name="Eval runs" stackId="1" fill="#7254A3" isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </Card>
            <RunLoop onDone={overview.reload} watermarks={d.watermarks || []} loops={d.loops || []} />
          </>
        )
      }}</Guard>
    </>
  )
}
