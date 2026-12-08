import { useEffect, useState } from 'react'
import { api, fmtTs, short, useApi, useJob } from '../api'
import { Card, Empty, Guard, Head } from '../components/ui'
import { TraceDrawer } from './Traces'

// Step 8: Cortex Code reviews the agent against the evidence (failing eval answers, judge reasons, weak concepts) and
// proposes changes to the agent's instructions or its semantic view. Accepted ones become runnable in Experiments.

// Split into lines, or sentences when the text is one paragraph, then LCS-diff.
const units = (t) => {
  const s = String(t || '').replace(/\r/g, '')
  const lines = s.split('\n')
  return lines.length > 2 ? lines : s.split(/(?<=[.!?])\s+/)
}
export function diffUnits(a, b) {
  const A = units(a), B = units(b)
  const n = A.length, m = B.length
  const L = Array.from({ length: n + 1 }, () => Array.from({ length: m + 1 }, () => 0))
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1])
  const out = []
  let i = 0, j = 0
  while (i < n && j < m) {
    if (A[i] === B[j]) { out.push({ t: 'same', s: A[i] }); i++; j++ } else if (L[i + 1][j] >= L[i][j + 1]) { out.push({ t: 'del', s: A[i] }); i++ } else { out.push({ t: 'add', s: B[j] }); j++ }
  }
  while (i < n) out.push({ t: 'del', s: A[i++] })
  while (j < m) out.push({ t: 'add', s: B[j++] })
  return out
}
export function Diff({ before, after }) {
  return <div className="dif">{diffUnits(before, after).map((d, k) => (
    <div key={k} className={`dif-${d.t}`}><span className="dif-m">{d.t === 'add' ? '+' : d.t === 'del' ? '−' : ' '}</span>{d.s || ' '}</div>))}</div>
}

const STATUS = { drafted: 'to review', accepted: 'accepted', rejected: 'rejected' }

const SCOPES = [['instructions', 'Agent instructions'], ['semantic_view', 'Semantic view'], ['', 'Both']]

export default function Improve() {
  const r = useApi('/improve')
  const [jobId, setJobId] = useState(null)
  const [focus, setFocus] = useState('')
  const [picked, setPicked] = useState([])   // concept ids to focus on
  const [err, setErr] = useState(null)
  const [filter, setFilter] = useState('drafted')
  const [trace, setTrace] = useState(null)
  const [over, setOver] = useState({})       // brief id -> {STATUS, CHANGE} just set, shown until the reload lands
  useEffect(() => { setOver({}) }, [r.data])
  const job = useJob(jobId, 3000)
  useEffect(() => { if (job && job.status !== 'RUNNING') { setJobId(null); r.reload() } }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const run = r.data?.running?.[0]; if (run && !jobId) setJobId(run.job_id) }, [r.data]) // eslint-disable-line react-hooks/exhaustive-deps
  const ask = async () => {
    setErr(null)
    try { setJobId((await api('/improve/suggest', { method: 'POST', body: { focus: focus || null, concepts: picked.length ? picked : null } })).job_id) } catch (e) { setErr(String(e)) }
  }
  const running = !!jobId
  const toggle = (id) => setPicked(picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id])
  return (
    <>
      <Head title="Improve the agent"
        sub="Ask Cortex Code to review the agent against what the evals found, then accept the changes worth testing. Nothing here touches production." />
      {err && <div className="card bad-text" style={{ marginBottom: 12 }}>{err}</div>}
      <Guard res={r}>{(d) => {
        const all = d.suggestions.map((s) => (over[s.BRIEF_ID] ? { ...s, ...over[s.BRIEF_ID] } : s))
        const rows = all.filter((s) => filter === 'all' || s.STATUS === filter)
        const count = (st) => all.filter((s) => s.STATUS === st).length
        const latest = d.batches[0]
        return (
          <>
            <Card title="Cortex Code review" style={{ marginBottom: 16 }}
              sub={<>Cortex Code is Snowflake's coding agent. The flywheel starts a session through the Cortex Agent SDK, hands it the evidence, and gets structured suggestions back.</>}>
              <div className="cc-grid">
                <div className="cc-how small">
                  <div><b>Reads</b> the {d.prod_alias} agent spec, its semantic view{Object.keys(d.tools || {}).length === 1 ? '' : 's'} ({Object.values(d.tools || {}).map((v) => String(v).split('.').pop()).join(', ') || 'none'}), production's failing eval answers with the judges' reasons, and the weakest concepts.</div>
                  <div><b>Can only look.</b> Its SQL tool is limited to single SELECT / SHOW / DESCRIBE statements; anything else is refused before it runs.</div>
                  <div><b>Returns</b> concrete edits (rewritten instructions, or find → replace edits to the semantic view DDL) with the evidence behind each. Accepted semantic-view edits are applied to a copy, never the original.</div>
                  <ConceptTable d={d} picked={picked} toggle={toggle} disabled={running} />
                </div>
                <div className="cc-ask">
                  <div className="small muted">What may it change?</div>
                  <div className="seg cc-scope">{SCOPES.map(([k, l]) => <button key={k} className={focus === k ? 'on' : ''} disabled={running} onClick={() => setFocus(k)}>{l}</button>)}</div>
                  <button className="btn primary" style={{ marginTop: 10, width: '100%' }} disabled={running} onClick={ask}>{running ? 'Cortex Code is reviewing…' : picked.length ? `Ask Cortex Code about ${picked.length} concept${picked.length === 1 ? '' : 's'}` : 'Ask Cortex Code for suggestions'}</button>
                  <div className="small muted" style={{ marginTop: 4 }}>{picked.length ? <>Focused on the ticked concepts · <button className="linkish small" disabled={running} onClick={() => picked.forEach(toggle)}>clear</button> · </> : 'All failing answers, or tick concepts on the left to focus. '}Usually 2–6 minutes.</div>
                </div>
              </div>
              {running && <Progress job={job} />}
              {job?.status === 'FAILED' && <div className="small bad-text" style={{ marginTop: 8 }}>{job.error}</div>}
              {latest?.summary && !running && <div className="note-box small" style={{ marginTop: 10 }}><b>Last review</b> ({fmtTs(latest.created)}{latest.focus_concepts?.length ? ` · focus: ${latest.focus_concepts.join(', ')}` : ''}): {latest.summary}</div>}
            </Card>

            <div className="row" style={{ justifyContent: 'space-between', margin: '16px 0 10px' }}>
              <div className="seg">{[['drafted', `To review (${count('drafted')})`], ['accepted', `Accepted (${count('accepted')})`], ['rejected', `Rejected (${count('rejected')})`], ['all', 'All']].map(([k, l]) => (
                <button key={k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>{l}</button>))}</div>
              {count('accepted') > 0 && <span className="small muted">{count('accepted')} accepted · next: <a href="#lab">test them in Experiments</a>, alone or together, on any model</span>}
            </div>
            {rows.length ? rows.map((s) => <Suggestion key={s.BRIEF_ID} s={s} onChange={(patch) => setOver((o) => { const n = { ...o }; if (patch) n[s.BRIEF_ID] = patch; else delete n[s.BRIEF_ID]; return n })} onSaved={r.reload} onTrace={setTrace} />)
              : <Empty>{d.suggestions.length ? 'Nothing here.' : 'No suggestions yet. Ask Cortex Code once the eval set has run on production.'}</Empty>}
          </>)
      }}</Guard>
      {trace && <TraceDrawer id={trace} onClose={() => setTrace(null)} />}
    </>
  )
}

function Suggestion({ s, onChange, onSaved, onTrace }) {
  const c = s.CHANGE || {}
  const [edit, setEdit] = useState(false)
  const [after, setAfter] = useState(c.after || '')
  const [edits, setEdits] = useState(JSON.stringify(c.edits || [], null, 2))
  const [busy, setBusy] = useState(null)
  const [err, setErr] = useState(null)
  const isSv = s.KIND === 'semantic_view'
  // Show the decision at once; put it back if the save fails. Accepting a semantic-view change waits: it has to compile.
  const decide = async (decision) => {
    setBusy(decision); setErr(null)
    let body
    try {
      body = { decision }
      if (edit) { if (isSv) body.edits = JSON.parse(edits); else body.after = after }
    } catch (e) { setErr(`edits are not valid JSON: ${e.message}`); setBusy(null); return }
    const change = edit ? { ...c, ...(isSv ? { edits: body.edits } : { after: body.after }) } : c
    const slow = decision === 'accepted' && isSv
    if (!slow) { onChange({ STATUS: decision, CHANGE: change }); setEdit(false) }
    try {
      const x = await api(`/improve/${s.BRIEF_ID}`, { method: 'POST', body })
      if (slow) { onChange({ STATUS: decision, CHANGE: change, COPY_SV: x.copy_sv }); setEdit(false) }
      onSaved()
    } catch (e) { onChange(null); setErr(String(e)) } finally { setBusy(null) }
  }
  const problems = c.problems || []
  return (
    <div className={`card sug ${s.STATUS}`} style={{ marginBottom: 12 }}>
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'nowrap', gap: 10 }}>
        <div style={{ minWidth: 0 }}>
          <div className="row" style={{ gap: 6 }}>
            <span className={`pill ${isSv ? 'p-teal' : 'p-gray'}`}>{isSv ? 'semantic view' : `${c.target} instructions`}</span>
            {s.TAG && <span className="pill p-sky mono" title="Variants that test this suggestion are named after this tag">{s.TAG}</span>}
            <span className="small muted">{STATUS[s.STATUS] || s.STATUS} · {fmtTs(s.CREATED_AT)}{s.COPY_SV ? ` · copy ${s.COPY_SV.split('.').slice(-1)[0]}` : ''}</span>
          </div>
          <h3 style={{ margin: '6px 0 4px', fontSize: 15 }}>{s.TITLE}</h3>
        </div>
        <span className="row" style={{ gap: 4, flexWrap: 'nowrap' }}>
          {s.STATUS !== 'accepted' && <button className="btn sm primary" disabled={!!busy || (!edit && problems.length > 0)} onClick={() => decide('accepted')}
            title={isSv ? 'Creates a new semantic view copy with this change (the original is not touched)' : 'Make it available to Experiments'}>{busy === 'accepted' ? (isSv ? 'Creating copy…' : 'Accepting…') : edit ? 'Save and accept' : 'Accept'}</button>}
          {s.STATUS !== 'rejected' && <button className="btn sm" disabled={!!busy} onClick={() => decide('rejected')}>{busy === 'rejected' ? 'Rejecting…' : 'Reject'}</button>}
          {s.STATUS !== 'drafted' && <button className="btn sm" disabled={!!busy} onClick={() => decide('drafted')} title="Back to the review list">{busy === 'drafted' ? 'Moving back…' : 'Undo'}</button>}
          {s.STATUS !== 'accepted' && <button className="btn sm" onClick={() => setEdit(!edit)}>{edit ? 'Cancel edit' : 'Edit'}</button>}
        </span>
      </div>
      <div className="sug-grid">
        <div><div className="sug-k">Why</div><div className="small">{s.DIAGNOSIS}</div></div>
        <div><div className="sug-k">Expected impact</div><div className="small">{s.PROPOSED_CHANGE}</div></div>
        {c.risk_to_passing && <div><div className="sug-k">Risk to passing answers</div><div className="small">{c.risk_to_passing}</div></div>}
      </div>
      {(c.evidence_question_ids?.length > 0 || c.evidence_request_ids?.length > 0) && <div className="small" style={{ marginTop: 6 }}>
        <span className="muted">Evidence: </span>{(c.evidence_question_ids || []).length} eval question{(c.evidence_question_ids || []).length === 1 ? '' : 's'}
        {(c.evidence_request_ids || []).slice(0, 6).map((id) => <button key={id} className="linkish small" style={{ marginLeft: 6 }} onClick={() => onTrace(id)}>{id.slice(0, 8)}</button>)}</div>}
      <div className="sug-k" style={{ marginTop: 10 }}>Change</div>
      {!isSv ? (edit ? <textarea className="small" style={{ width: '100%', minHeight: 160 }} value={after} onChange={(e) => setAfter(e.target.value)} />
        : <Diff before={c.before} after={c.after} />)
        : edit ? <><div className="small muted">Exact find → replace edits on the semantic view DDL (JSON).</div>
          <textarea className="mono small" style={{ width: '100%', minHeight: 180 }} value={edits} onChange={(e) => setEdits(e.target.value)} /></>
          : <div>{(c.edits || []).map((e, i) => (
            <div key={i} className="sv-edit">
              {e.why && <div className="small muted" style={{ marginBottom: 4 }}>{e.why}</div>}
              <Diff before={e.find} after={e.replace} />
            </div>))}
            <div className="small muted">On {c.target}. Accepting creates a new view next to it; the original is never altered.</div></div>}
      {problems.length > 0 && <div className="small bad-text" style={{ marginTop: 6 }}>Can't apply as written: {problems.join('; ')}. Edit it, or reject.</div>}
      {s.COPY_STATUS === 'failed' && <div className="small bad-text" style={{ marginTop: 6 }}>Last copy attempt failed: {short(s.COPY_ERROR, 300)}</div>}
      {err && <div className="small bad-text" style={{ marginTop: 6 }}>{err}</div>}
    </div>
  )
}

function ConceptTable({ d, picked, toggle, disabled }) {
  const [all, setAll] = useState(false)
  const cs = d.concepts || []
  if (!cs.length) return null
  const shown = all ? cs : cs.slice(0, 8)
  const cell = (v) => (v.scored ? <><b className={v.passed / v.scored < d.threshold ? 'bad-text' : ''}>{Math.round((100 * v.passed) / v.scored)}%</b> <span className="muted">{v.passed}/{v.scored}</span></> : <span className="muted">–</span>)
  return (
    <div className="cc-weak">
      <div className="small"><b>What Concepts to Focus On Improving</b><span className="muted"> · business concepts, weakest first. Judged correct: production questions the correctness judge passed. Eval correct: eval-set questions {d.prod_alias} answered correctly. Red = under the pass threshold ({d.threshold}). Tick concepts to focus the review on them.</span></div>
      <table className="t plain small">
        <thead><tr><th style={{ width: 28 }} /><th>Concept</th><th>Production questions</th><th>Judged correct</th><th>Eval correct</th></tr></thead>
        <tbody>{shown.map((c) => (
          <tr key={c.id} className={picked.includes(c.id) ? 'sel' : ''}>
            <td><input type="checkbox" disabled={disabled} checked={picked.includes(c.id)} onChange={() => toggle(c.id)} /></td>
            <td>{c.name}</td><td>{c.prod || '–'}</td>
            <td>{cell(c.prod_judged)}</td><td>{cell(c.eval)}</td></tr>))}</tbody>
      </table>
      {cs.length > 8 && <button className="linkish small" style={{ marginTop: 6 }} onClick={() => setAll(!all)}>{all ? 'Show the weakest 8' : `Show all ${cs.length}`}</button>}
    </div>
  )
}

// One line while Cortex Code works: elapsed time, queries run, latest step. The full session log is behind a toggle.
function Progress({ job }) {
  const [open, setOpen] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t) }, [])
  const log = job?.log || []
  const secs = job?.started ? Math.max(0, Math.round(now / 1000 - job.started)) : 0
  const queries = log.filter((l) => l.startsWith('SQL ')).length
  const refused = log.filter((l) => l.startsWith('refused SQL ')).length
  const last = [...log].reverse().find((l) => /^(SQL|tool|refused) /.test(l)) || log[log.length - 1] || 'starting…'
  return (
    <div className="cc-prog small">
      <span className="spin" /> <b>Cortex Code is reviewing…</b>
      <span className="muted"> {Math.floor(secs / 60)}:{String(secs % 60).padStart(2, '0')} elapsed · {queries} quer{queries === 1 ? 'y' : 'ies'} run{refused ? ` · ${refused} refused (not read-only)` : ''}</span>
      <div className="muted cc-last">last: {last.replace(/^SQL /, '').slice(0, 140)}</div>
      <button className="linkish small" onClick={() => setOpen(!open)}>{open ? 'hide details' : 'show details'}</button>
      {open && <pre className="mono small cc-log">{log.join('\n') || 'starting…'}</pre>}
    </div>
  )
}
