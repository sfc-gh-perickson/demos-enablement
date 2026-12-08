import { useEffect, useState } from 'react'
import { api, useApi, useJob } from '../api'

// Onboard a Cortex Agent end to end: check what the account allows, then bootstrap, judges, loop task, existing eval
// runs, eval set v1 and a first loop pass (POST /agents -> ONBOARD_AGENT).
export default function AddAgent({ onDone, first }) {
  const [fqn, setFqn] = useState('')
  const inst = useApi('/install')
  const found = useApi('/install/agents')
  const sc = inst.data?.scope
  const prefix = sc ? `${sc.db}.${sc.schema ? `${sc.schema}.` : ''}` : ''
  useEffect(() => { if (prefix && !fqn) setFqn(prefix) }, [prefix]) // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (a) => { setFqn(a); setCheck(null) }
  const [evalSet, setEvalSet] = useState(true)
  const [scope, setScope] = useState('all')
  const [evalTable, setEvalTable] = useState('')
  const [check, setCheck] = useState(null)
  const [checking, setChecking] = useState(false)
  const [err, setErr] = useState(null)
  const [jobId, setJobId] = useState(null)
  const job = useJob(jobId, 3000)
  const valid = /^[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+$/.test(fqn.trim())
  const running = job?.status === 'RUNNING'

  const runCheck = async () => {
    setErr(null); setChecking(true)
    try { setCheck(await api(`/setup-check?fqn=${encodeURIComponent(fqn.trim())}`)) } catch (e) { setErr(String(e.message || e)) }
    setChecking(false)
  }
  const start = async () => {
    setErr(null)
    try {
      const j = await api('/agents', { method: 'POST', body: { fqn: fqn.trim(), build_eval_set: evalSet, trace_scope: scope, eval_table: evalTable.trim() || null } })
      setJobId(j.job_id)
    } catch (e) { setErr(String(e.message || e)) }
  }
  useEffect(() => { if (job?.status === 'DONE') onDone(job.agent_id) }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps

  const steps = job?.plan || []
  const state = (s) => job?.steps?.[s.step]?.status || (job?.step === s.step && running ? 'RUNNING' : null)
  return (
    <div className="onb">
      <h3>{first ? 'Add your first agent' : 'Add an agent'}</h3>
      <p className="small muted">The flywheel reads the agent's versions, tools and semantic views, drafts personas, rules and business
        concepts, sets up judges and a (suspended) scheduled loop, links any existing Cortex evaluation runs, and can build a first eval set.
        Nothing about the agent itself changes.</p>
      {sc && <p className="small muted">This install covers agents in <b>{inst.data.label}</b>.</p>}
      {!jobId && found.data?.agents?.length > 0 && <div className="small" style={{ margin: '4px 0 8px' }}>
        <div className="muted">Agents in scope not added yet:</div>
        <div className="row" style={{ gap: 4, flexWrap: 'wrap', marginTop: 4 }}>
          {found.data.agents.map((a) => (
            <button key={a} className={`btn ${fqn.trim().toUpperCase() === a ? 'primary' : ''}`} title={a} onClick={() => pick(a)}>
              {a.slice(prefix.length) || a}</button>))}
        </div></div>}
      <label className="onb-f">Agent<input value={fqn} onChange={(e) => { setFqn(e.target.value); setCheck(null) }} placeholder={`${prefix || 'DATABASE.SCHEMA.'}AGENT_NAME`} disabled={!!jobId} /></label>
      <div className="row" style={{ gap: 6, margin: '6px 0 10px' }}>
        <button className="btn" disabled={!valid || checking || !!jobId} onClick={runCheck}>{checking ? 'Checking…' : 'Check setup'}</button>
        <span className="small muted">read-only: tests the agent, models and observability</span>
      </div>
      {check && <div className="onb-checks">
        {check.checks.map((c) => (
          <div key={c.key} className={`onb-check ${c.ok ? (c.fix ? 'warn' : 'ok') : 'bad'}`}>
            <span className="onb-dot" />
            <div><b>{c.label}</b> <span className="small muted">{c.detail}</span>{c.fix && <div className="small">{c.fix}</div>}</div>
          </div>))}
      </div>}
      <label className="small row" style={{ gap: 6, marginTop: 4 }}>Traces to analyse
        <select value={scope} disabled={!!jobId} onChange={(e) => setScope(e.target.value)}>
          <option value="all">Production and evaluations</option><option value="eval_set">Eval-set runs only</option></select></label>
      <label className="small" style={{ display: 'block', marginTop: 6 }}>Existing eval table (optional)
        <input className="input" style={{ width: '100%' }} placeholder="DB.SCHEMA.TABLE with INPUT_QUERY, GROUND_TRUTH" value={evalTable}
          disabled={!!jobId} onChange={(e) => setEvalTable(e.target.value)} />
        <span className="muted">Becomes eval set v1 as-is; no questions are generated.</span></label>
      <label className="small row" style={{ gap: 6, marginTop: 4 }}><input type="checkbox" checked={evalSet} disabled={!!jobId} onChange={(e) => setEvalSet(e.target.checked)} />
        if the agent has no eval set, build v1 now (generated questions with expected answers from the governed SQL; a few AI calls)</label>
      <div className="row" style={{ gap: 6, marginTop: 12 }}>
        <button className="btn primary" disabled={!valid || !!jobId || (check && check.checks.some((c) => !c.ok && c.key === 'agent'))} onClick={start}>Add agent</button>
        {check && !check.ok && !jobId && <span className="small muted">Some checks failed; onboarding still runs and skips what it can't do.</span>}
      </div>
      {err && <div className="small bad-text" style={{ marginTop: 8 }}>{err}</div>}
      {jobId && <div className="onb-steps">
        {steps.map((s) => {
          const st = state(s)
          const d = job?.steps?.[s.step]?.detail
          return (
            <div key={s.step} className={`onb-step ${String(st || 'todo').toLowerCase()}`}>
              <span className="onb-dot" /><span>{s.label}</span>
              <span className="small muted">{st === 'RUNNING' ? 'running…' : st === 'SKIPPED' ? (d?.skipped || 'skipped') : st === 'FAILED' ? (d?.error || 'failed') : st === 'DONE' ? 'done' : ''}</span>
            </div>)
        })}
        {job?.status === 'FAILED' && <div className="small bad-text">{job.error}</div>}
        {job?.status === 'DONE' && <div className="small" style={{ marginTop: 6 }}>Done. Next: <b>Simulate</b> sends questions to the agent; traces
          appear 1–2 minutes later and the loop picks them up.</div>}
      </div>}
    </div>
  )
}
