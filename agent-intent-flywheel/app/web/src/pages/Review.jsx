import { ExportConfig } from './Judges'
import { useEffect, useState } from 'react'
import { api, commit, fmtTs, short, useApi, useJob } from '../api'
import { JudgeScores } from '../components/ConceptPanel'
import { Card, Drawer, Empty, Guard, Head } from '../components/ui'
import { TraceBody, TraceDrawer } from './Traces'

// Step 5 of the story: review what production answers badly where the eval set is thin, turn it into eval questions
// (expected answer from the governed SQL), approve, then create the next eval-set version (existing + approved) and run it.
const scoresOf = (r) => Object.fromEntries(Object.entries(r.JUDGES || {}).map(([k, v]) => [k, v.score]))
const SOURCE = { PROD_LOW: 'answered poorly in production', UNCOVERED: 'asked about, no eval question', UNDER: 'asked about, few eval questions',
  LOW_SCORE: 'low production scores' }

function Questions() {
  const r = useApi('/review-queue')
  const [open, setOpen] = useState(null)
  const [jobs, setJobs] = useState({})       // request_id -> draft job id
  const [msg, setMsg] = useState(null)
  const [busy, setBusy] = useState(null)
  const [review, setReview] = useState(null)   // suggestion_id open in the review drawer
  const call = async (fn) => { setMsg(null); try { await fn() } catch (e) { setMsg(String(e)) } }
  const draft = (c, method = 'cortex_code') => call(async () => {
    const j = await api('/review-queue/draft', { method: 'POST', body: { request_id: c.REQUEST_ID, concept_id: c.WEAK_CONCEPTS[0]?.concept_id || c.CONCEPTS[0], method } })
    setJobs((x) => ({ ...x, [c.REQUEST_ID]: j.job_id }))
  })
  const dismiss = (c) => {
    setMsg(null)
    r.patch((d) => ({ ...d, candidates: d.candidates.filter((x) => x.REQUEST_ID !== c.REQUEST_ID) }))
    commit(r, () => api('/review-queue/dismiss', { method: 'POST', body: { request_id: c.REQUEST_ID, concept_id: c.CONCEPTS[0] } }), setMsg)
  }
  const decide = (s, decision) => {
    setMsg(null)
    // move the draft between "Review drafts" and "Approved" right away; reject / dismiss just drops it
    const to = /^accept|^approv/.test(decision) ? 'approved' : decision === 'reopen' ? 'to_review' : null
    r.patch((d) => {
      const out = { ...d, to_review: d.to_review.filter((x) => x.SUGGESTION_ID !== s.SUGGESTION_ID),
        approved: d.approved.filter((x) => x.SUGGESTION_ID !== s.SUGGESTION_ID) }
      if (to) out[to] = [{ ...s, STATUS: to === 'approved' ? 'accepted' : 'suggested' }, ...out[to]]
      return out
    })
    commit(r, () => api(`/review-queue/${s.SUGGESTION_ID}`, { method: 'POST', body: { decision } }), setMsg)
  }
  const next = (d) => call(async () => {
    setBusy('next')
    try {
      const x = await api('/eval-set/next', { method: 'POST', body: { run: true } })
      setMsg(`Created eval set v${x.dataset_version} (${x.rows} questions, +${x.added}). ${x.run ? `Running it on ${d.prod_alias} now; results appear in Evaluation Results.` : ''}`)
      r.reload()
    } finally { setBusy(null) }
  })
  return (
    <>
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 12 }}>
        <div className="small muted" style={{ maxWidth: 820 }}>Production questions the judges say were answered badly, on concepts the eval set does not cover or barely covers.
          Draft an expected answer, approve, and they join the next eval set version.</div>
        <GapButton onDone={r.reload} /></div>
      {msg && <div className="card" style={{ marginBottom: 12 }}>{msg}</div>}
      <Guard res={r}>{(d) => (
        <>
          <Card title={`1. Answered poorly, not well tested (${d.candidates.length})`}
            sub={<>Questions the agent got wrong (correctness judge below {d.threshold}) on concepts eval set v{d.eval_version ?? '–'} barely tests.
              <b> Draft expected answer</b> has Cortex Code write the correct answer from governed SQL and check it (1–3 min); you review it in step 2.</>}>
            {d.candidates.length ? d.candidates.map((c) => (
              <Candidate key={c.REQUEST_ID} c={c} labels={d.labels} jobId={jobs[c.REQUEST_ID]} onOpen={() => setOpen(c.REQUEST_ID)}
                onDraft={(m) => draft(c, m)} onDismiss={() => dismiss(c)} onDrafted={r.reload} />))
              : <Empty>Nothing to review: production answers on under-tested concepts were judged correct.</Empty>}
          </Card>
          <Card title={`2. Review drafts (${d.to_review.length})`} style={{ marginTop: 16 }}
            sub="Each draft is the question plus an expected answer from the governed SQL. Approve the ones that belong in the eval set.">
            {d.to_review.length ? d.to_review.map((s) => <Draft key={s.SUGGESTION_ID} s={s} onDecide={(x) => decide(s, x)} onReview={() => setReview(s.SUGGESTION_ID)} />)
              : <Empty>No drafts waiting. Draft questions from step 1, or from a cell on the Personas page.</Empty>}
          </Card>
          <Card title={`3. Approved for eval set v${(d.eval_version || 0) + 1} (${d.approved.length})`} style={{ marginTop: 16 }}
            sub={`These join the ${d.eval_questions} existing questions when you create the next version.`}>
            {d.approved.length ? d.approved.map((s) => (
              <div key={s.SUGGESTION_ID} className="pm-q row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8 }}>
                <div style={{ minWidth: 0, flex: 1 }}><div className="small"><b>{s.QUESTION}</b></div><div className="small muted">{s.CONCEPT_NAME || s.CONCEPT_ID} · {SOURCE[s.REASON] || s.REASON}{s.PERSONA_NAME ? ` · ${s.PERSONA_NAME}` : ''}</div></div>
                <span className="q-act"><button className="btn sm" onClick={() => decide(s, 'reopen')}>Undo</button></span>
              </div>)) : <Empty>Nothing approved yet.</Empty>}
          </Card>
          <div style={{ marginTop: 16 }}><NextEvalBar d={d} busy={busy === 'next'} onNext={() => next(d)} /></div>
          <Escalations />
        </>)}</Guard>
      {open && (() => {
        const c = (r.data?.candidates || []).find((x) => x.REQUEST_ID === open)
        const running = c && jobs[c.REQUEST_ID] && !r.data?.to_review?.some((s) => (s.SOURCE_REQUESTS || []).includes(c.REQUEST_ID))
        return <TraceDrawer id={open} onClose={() => setOpen(null)} actions={c && <>
          <span className="small muted" style={{ flex: 1 }}>Answered poorly on a concept the eval set barely tests.</span>
          <button className="btn sm primary" disabled={!!running} onClick={() => { draft(c); setOpen(null) }}
            title="Cortex Code writes and checks the expected answer from governed SQL (1-3 min); it then appears under Review drafts">
            {running ? 'Drafting…' : 'Draft expected answer'}</button>
          <button className="btn sm" onClick={() => { dismiss(c); setOpen(null) }}>Not a gap</button></>} />
      })()}
      {review && r.data && (() => {
        const s = r.data.to_review.find((x) => x.SUGGESTION_ID === review)
        return s ? <DraftDrawer key={review} s={s} onClose={() => setReview(null)} onSaved={r.reload}
          onDecide={async (x) => { await decide(s, x); setReview(null) }} /> : null
      })()}
    </>
  )
}

// Concepts production asks about that the eval set does not test at all, even when answered well: write one question each.
function GapButton({ onDone }) {
  const [jobId, setJobId] = useState(null)
  const [err, setErr] = useState(null)
  const job = useJob(jobId)
  useEffect(() => { if (job && job.status !== 'RUNNING') onDone() }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const res = job?.status === 'DONE' ? job.result || {} : null
  const start = async () => {
    setErr(null)
    try { setJobId((await api('/suggestions/generate', { method: 'POST', body: { n: 3 } })).job_id) } catch (e) { setErr(String(e.message || e)) }
  }
  return (
    <div style={{ textAlign: 'right', maxWidth: 420 }}>
      <button className="btn" disabled={job?.status === 'RUNNING'} onClick={start}
        title="Writes one eval question for each of up to 3 concepts the eval set does not test (or that score low), then Cortex Code drafts its expected answer (1-3 min each). They appear under Review drafts.">
        {job?.status === 'RUNNING' ? 'Drafting…' : 'Draft questions for untested concepts'}</button>
      {job?.status === 'RUNNING' && <div className="small muted cc-last">{job.log?.at(-1) || 'starting…'}</div>}
      {res && <div className="small muted">{res.suggested ? `${res.drafted} of ${res.suggested} drafted; see Review drafts.` : (res.note || 'Nothing to draft.')}</div>}
      {(err || job?.status === 'FAILED') && <div className="small bad-text">{err || job.error}</div>}
    </div>)
}

// Rows escalated by a trusted (frozen) judge; empty until a judge is trusted.
function Escalations() {
  const r = useApi('/review')
  const act = (x, decision) => {
    const id = x.QUEUE_ID || x.ESCALATION_ID
    r.patch((d) => ({ ...d, escalations: d.escalations.map((e) => ((e.QUEUE_ID || e.ESCALATION_ID) === id ? { ...e, STATUS: decision } : e)) }))
    commit(r, () => api(`/review/escalation/${id}`, { method: 'POST', body: { decision } }))
  }
  const rows = (r.data?.escalations || []).filter((x) => !['approved', 'rejected'].includes(String(x.STATUS).toLowerCase()))
  if (!rows.length) return null
  return (
    <Card title={`From trusted judges (${rows.length})`} style={{ marginTop: 16 }} sub="Drafted automatically when a frozen judge scores a concept low and the eval set barely covers it.">
      {rows.map((x) => (
        <div key={x.QUEUE_ID || x.ESCALATION_ID} className="pm-q row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8 }}>
          <div style={{ minWidth: 0, flex: 1 }}><div className="small"><b>{short(x.QUESTION, 200)}</b></div><div className="small muted">{x.CONCEPT_ID}</div></div>
          <span className="q-act">
            <button className="btn sm primary" onClick={() => act(x, 'approved')}>Approve</button>
            <button className="btn sm" onClick={() => act(x, 'rejected')}>Reject</button></span></div>))}
    </Card>
  )
}

function NextEvalBar({ d, busy, onNext }) {
  const n = d.approved.length
  return (
    <div className="evalbar">
      <div className="evalbar-main">
        <div className="evalbar-title">4. Create the next version <span className="muted">· eval set v{d.eval_version ?? '–'} has {d.eval_questions} questions</span></div>
        <div className="evalbar-status">{n ? <>Next: <b>v{(d.eval_version || 0) + 1}</b> = {d.eval_questions} existing + <b>{n}</b> approved = {d.eval_questions + n} questions, then run on {d.prod_alias}.</>
          : <span className="muted">Approve questions below to build the next version.</span>}</div>
      </div>
      <div className="evalbar-actions">
        <button className="btn primary" disabled={!n || busy} onClick={onNext}>{busy ? 'Creating…' : `Create v${(d.eval_version || 0) + 1} and run on production`}</button>
      </div>
    </div>
  )
}

function Candidate({ c, labels, jobId, onOpen, onDraft, onDismiss, onDrafted }) {
  const job = useJob(jobId)
  useEffect(() => { if (job && job.status !== 'RUNNING') onDrafted() }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const corr = c.JUDGES?.answer_correctness_rf
  return (
    <div className="pm-q">
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8, alignItems: 'flex-start' }}>
        <div style={{ minWidth: 0, flex: 1 }}>
          <button className="linkish" onClick={onOpen}><b>{short(c.QUESTION, 220)}</b></button>
          <div className="small muted">{c.PERSONA || 'unknown persona'} · {fmtTs(c.START_TS)} · {(c.WEAK_CONCEPTS.length ? c.WEAK_CONCEPTS : []).map((w) => `${w.name}: ${w.eval_questions} eval question${w.eval_questions === 1 ? '' : 's'}`).join(' · ') || 'no concept matched'}</div>
          <div style={{ marginTop: 3 }}><JudgeScores scores={scoresOf(c)} labels={labels} /></div>
          {corr?.reason && <div className="small muted" style={{ marginTop: 3 }}>Why: {corr.reason}</div>}
        </div>
        <span className="q-act">
          <button className="btn sm primary" disabled={job?.status === 'RUNNING'} onClick={() => onDraft('cortex_code')}
            title="Cortex Code reads the semantic view, runs and fixes queries, and checks the result before writing the expected answer (1-3 min)">{job?.status === 'RUNNING' ? 'Drafting…' : 'Draft expected answer'}</button>
          <button className="btn sm" onClick={onDismiss} title="Remove it from the queue: not a gap worth testing">Not a gap</button>
        </span>
      </div>
      {job?.status === 'RUNNING' && <div className="small muted cc-last" style={{ marginTop: 4 }}>{job.method === 'quick' ? 'Writing and running one query…'
        : `Cortex Code: ${[...(job.log || [])].reverse().find((l) => /^(SQL|tool|checking)/.test(l)) || 'reading the semantic view…'}`}</div>}
      {job?.status === 'FAILED' && <div className="small bad-text">{job.error}</div>}
    </div>
  )
}

function Draft({ s, onDecide, onReview }) {
  const dr = s.DRAFT || {}
  const ok = dr.ok && dr.ground_truth
  return (
    <div className="pm-q">
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8, alignItems: 'flex-start' }}>
        <div style={{ minWidth: 0, flex: 1 }}>
          <button className="linkish" onClick={onReview}><b>{s.QUESTION}</b></button>
          <div className="small muted">{s.CONCEPT_NAME || s.CONCEPT_ID} · {SOURCE[s.REASON] || s.REASON}{s.PERSONA_NAME ? ` · ${s.PERSONA_NAME}` : ''} · {fmtTs(s.CREATED_AT)}{dr.edited ? ' · edited' : ''}
            {dr.method === 'cortex_code' ? ' · drafted and checked by Cortex Code' : dr.method === 'quick' ? ' · fast draft (single query)' : ''}</div>
          <div className="small" style={{ marginTop: 4 }}><span className="muted">Expected answer:</span> {ok ? short(dr.ground_truth.ground_truth_output, 240) : <span className="bad-text">{dr.error || 'could not be drafted'}</span>}</div>
          {dr.truncated && <div className="small bad-text">Check: the query hit the row limit, so the expected answer may not be a single aggregate.</div>}
        </div>
        <span className="q-act">
          <button className="btn sm" onClick={onReview} title="See the production trace, the SQL, and edit the question or expected answer">Review</button>
          <button className="btn sm primary" disabled={!ok} onClick={() => onDecide('approved')} title={ok ? 'Add to the next eval set version' : 'No expected answer yet'}>Approve</button>
          <button className="btn sm" onClick={() => onDecide('rejected')}>Reject</button>
        </span>
      </div>
    </div>
  )
}

// Full review of one draft: editable question + expected answer, the SQL behind it, and the production trace it came from.
function DraftDrawer({ s, onClose, onSaved, onDecide }) {
  const dr = s.DRAFT || {}
  const [qText, setQ] = useState(s.QUESTION || dr.question || '')
  const [exp, setExp] = useState(dr.ground_truth?.ground_truth_output || '')
  const [err, setErr] = useState(null)
  const [saving, setSaving] = useState(false)
  const dirty = qText !== (s.QUESTION || dr.question || '') || exp !== (dr.ground_truth?.ground_truth_output || '')
  const save = async () => {
    setErr(null); setSaving(true)
    try { await api(`/review-queue/${s.SUGGESTION_ID}/edit`, { method: 'POST', body: { question: qText, expected: exp } }); await onSaved(); return true }
    catch (e) { setErr(String(e)); return false } finally { setSaving(false) }
  }
  const approve = async () => { if (dirty && !(await save())) return; onDecide('approved') }
  const srcs = s.SOURCE_REQUESTS || []
  return (
    <Drawer onClose={onClose}>
      <h3>Review draft eval question</h3>
      <div className="small muted">{s.CONCEPT_NAME || s.CONCEPT_ID} · {SOURCE[s.REASON] || s.REASON}{s.PERSONA_NAME ? ` · ${s.PERSONA_NAME}` : ''} · {fmtTs(s.CREATED_AT)}</div>
      <Card title="Question" style={{ marginTop: 12 }} sub="As it will be asked in the eval set.">
        <textarea className="mono small" style={{ width: '100%', minHeight: 60 }} value={qText} onChange={(e) => setQ(e.target.value)} />
      </Card>
      <Card title="Expected answer" style={{ marginTop: 12 }} sub={`${dr.method === 'cortex_code' ? 'Drafted by Cortex Code from the checked query below' : 'Drafted from the governed SQL below'}. Correct it if needed; the correctness judges compare the agent's answer to this.`}>
        {!dr.ok && <div className="small bad-text" style={{ marginBottom: 6 }}>{dr.error || 'Could not be drafted automatically; write the expected answer yourself.'}</div>}
        {dr.truncated && <div className="small bad-text" style={{ marginBottom: 6 }}>The query hit the row limit, so this may not be a single aggregate.</div>}
        <textarea className="small" style={{ width: '100%', minHeight: 120 }} value={exp} onChange={(e) => setExp(e.target.value)} />
      </Card>
      <Card title="SQL behind the expected answer" style={{ marginTop: 12 }}>
        <pre className="mono small jd-pre">{dr.sql || '(no SQL: the expected behaviour is to decline)'}</pre>
      </Card>
      {(dr.checked?.length > 0 || dr.caveats) && <Card title="What Cortex Code checked" style={{ marginTop: 12 }} sub="Its own notes on the queries it ran to reach this answer; the final query was re-run by the flywheel.">
        {dr.checked?.length > 0 && <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>{dr.checked.map((c, i) => <li key={i}>{c}</li>)}</ul>}
        {dr.caveats && <div className="small" style={{ marginTop: 6 }}><b>Double-check:</b> {dr.caveats}</div>}
        {dr.rows?.length > 0 && <div className="small muted" style={{ marginTop: 6 }}>Final query returned {dr.rows.length}{dr.truncated ? '+' : ''} row{dr.rows.length === 1 ? '' : 's'}.</div>}
      </Card>}
      {err && <div className="small bad-text" style={{ marginTop: 8 }}>{err}</div>}
      <div className="row" style={{ gap: 6, marginTop: 12 }}>
        <button className="btn primary" disabled={saving || !qText.trim() || !exp.trim()} onClick={approve}>{dirty ? 'Save and approve' : 'Approve'}</button>
        <button className="btn" disabled={saving || !dirty} onClick={save}>{saving ? 'Saving…' : 'Save edits'}</button>
        <button className="btn" onClick={() => onDecide('rejected')}>Reject</button>
      </div>
      {srcs.map((x) => (
        <Card key={x} title={`Production trace ${x.slice(0, 8)}`} sub="What the agent actually answered, and how the judges scored it." style={{ marginTop: 16 }}>
          <TraceBody id={x} />
        </Card>))}
    </Drawer>
  )
}

// Step 6: one page for everything that goes into the next eval run: its questions, how each run is scored, the config.
export default function ConfigureEvaluation() {
  useEffect(() => {   // #review-metrics (from the Judges page) scrolls to the scoring section
    if (window.location.hash.includes('metrics')) setTimeout(() => document.getElementById('cfg-scoring')?.scrollIntoView({ behavior: 'smooth' }), 300)
  }, [])
  return (
    <>
      <Head title="Configure Evaluation" sub="What the next eval run tests and how it is scored: new questions from production gaps, the metrics and judges that score every run, and the config to run it anywhere." />
      <div className="cfg-nav small"><a href="#cfg-questions" onClick={(e) => { e.preventDefault(); document.getElementById('cfg-questions')?.scrollIntoView({ behavior: 'smooth' }) }}>1 · Questions</a>
        <a href="#cfg-scoring" onClick={(e) => { e.preventDefault(); document.getElementById('cfg-scoring')?.scrollIntoView({ behavior: 'smooth' }) }}>2 · How runs are scored</a>
        <a href="#cfg-export" onClick={(e) => { e.preventDefault(); document.getElementById('cfg-export')?.scrollIntoView({ behavior: 'smooth' }) }}>3 · Export the config</a></div>
      <section id="cfg-questions"><h2 className="cfg-h">1 · Questions</h2><Questions /></section>
      <section id="cfg-scoring"><h2 className="cfg-h">2 · How runs are scored</h2><Metrics /></section>
      <section id="cfg-export"><h2 className="cfg-h">3 · Export the config</h2><Card><ExportConfig /></Card></section>
    </>
  )
}

function Metrics() {
  const m = useApi('/eval-metrics')
  const j = useApi('/judges')
  const conf = useApi('/judges/confidence')
  const [on, setOn] = useState(null)        // built-ins override until saved
  const [promoted, setPromoted] = useState(null)
  const [err, setErr] = useState(null)
  const [bf, setBf] = useState(null)        // { metric, job_id } of the production backfill started by the last promote
  const bfJob = useJob(bf?.job_id)
  const builtinsOn = on ?? (m.data?.builtins || []).filter((b) => b.on).map((b) => b.metric)
  const prom = promoted ?? m.data?.promoted ?? []
  const saveBuiltins = async (next) => {
    setErr(null); setOn(next)
    try { await api('/eval-metrics', { method: 'POST', body: { metrics: next } }) } catch (e) { setErr(String(e)); setOn(null) }
  }
  const promote = async (id, v) => {
    setErr(null)
    const metric = id.split('@')[0]
    const before = prom
    setPromoted([...prom.filter((p) => !p.startsWith(`${metric}@`)), ...(v ? [id] : [])])   // tick shows now
    try {
      const res = await api('/judges/promote', { method: 'POST', body: { judge_version_id: id, on: v } })
      setPromoted(res.promoted)
      if (res.backfill_job_id) setBf({ metric: id.split('@')[0], job_id: res.backfill_job_id })
    } catch (e) { setErr(String(e)); setPromoted(before) }
  }
  const pc = (v) => (v == null ? '–' : `${Math.round(100 * v)}%`)
  return (
    <Guard res={m}>{(d) => (
      <>
        {err && <div className="card bad-text" style={{ marginBottom: 12 }}>{err}</div>}
        <Card title="Built-in Cortex metrics" sub="Scored by Cortex Agent Evaluations in every eval run the flywheel starts.">
          {d.builtins.map((b) => (
            <label key={b.metric} className="cfg-row">
              <input type="checkbox" checked={builtinsOn.includes(b.metric)}
                onChange={(e) => saveBuiltins(e.target.checked ? [...builtinsOn, b.metric] : builtinsOn.filter((x) => x !== b.metric))} />
              <span><b>{b.label}</b> <span className="muted small">{b.metric}</span>
                <div className="small muted">{b.ground_truth ? `compares with ${b.needs} in each eval question` : b.needs}</div></span>
            </label>))}
        </Card>
        <Card title="Flywheel judges in eval runs" style={{ marginTop: 16 }}
          sub="Ticked judges score every eval run as custom metrics, pinned to the version shown; the app then stops scoring those runs itself. Ticking one also scores every production trace it has not scored yet, so production numbers use the same version. Build and calibrate judges on the Judges page.">
          <Guard res={j}>{(jd) => jd.judges.filter((x) => x.ACTIVE).map((x) => {
            const id = x.ACTIVE.JUDGE_VERSION_ID
            const pinned = prom.find((p) => p.startsWith(`${x.METRIC}@`))
            const c = conf.data?.judges?.[x.METRIC]
            return (
              <div key={x.METRIC} className="cfg-row">
                <input type="checkbox" checked={!!pinned} onChange={(e) => promote(id, e.target.checked)} />
                <span style={{ flex: 1 }}><b>{x.LABEL}</b> <span className="muted small">{pinned || id}</span>
                  {' '}{x.ACTIVE.STATUS === 'FROZEN' ? <span className="pill p-teal">calibrated</span> : <span className="pill p-gray">not calibrated</span>}
                  <div className="small muted">{c && c.n >= 5
                    ? <>when it says pass it is right {pc(c.ppv)}{c.ppv_ci ? ` (likely ${pc(c.ppv_ci[0])}–${pc(c.ppv_ci[1])})` : ''} · κ {c.kappa == null ? '–' : c.kappa.toFixed(2)} · {c.n} labels</>
                    : `${c?.n ?? 0} labelled traces: no estimate of how often it is right yet`}</div>
                  {bf?.metric === x.METRIC && <div className="small cc-progress">{!bfJob || bfJob.status === 'RUNNING'
                    ? <>Scoring production traces with {pinned || id}… {bfJob?.log?.at(-1) || ''}</>
                    : bfJob.status === 'DONE' ? <>Production traces scored with {bfJob.result?.judge_version_id}: {bfJob.result?.scored} new
                      {bfJob.result?.traces > bfJob.result?.scored ? ` (${bfJob.result.traces - bfJob.result.scored} skipped, e.g. no tool steps)` : ''}</>
                      : <span className="bad-text">Scoring production failed: {bfJob.error}</span>}</div>}
                  {pinned && pinned !== id && <div className="small">Runs use {pinned}; newest is {id}. <button className="linkish small" onClick={() => promote(id, true)}>use {id}</button></div>}
                </span>
              </div>)
          })}</Guard>
        </Card>
      </>)}</Guard>
  )
}
