import { useState } from 'react'
import { api, num, short, useApi, useJob } from '../api'
import { Card, Empty, Guard, Head } from '../components/ui'
import { TraceDrawer } from './Traces'

// Step 1 of the story: who asks the agent what. Personas come from the bootstrap (editable here); who asked each
// production question is the simulator's truth, a user -> persona mapping, or inferred from the question (AI_CLASSIFY).
const LIT = { sql: 'reads SQL and raw numbers', dashboards: 'reads tables and charts', narrative: 'wants a short story first' }
const methodLabel = (m) => ({ SIM: 'simulated', USER_MAP: 'mapped user', INFERRED: 'inferred' }[m] || 'unknown')

export default function Personas() {
  const r = useApi('/personas')
  const [axis, setAxis] = useState('type')
  const m = useApi(`/personas/matrix?axis=${axis}`)
  const [cell, setCell] = useState(null)
  const [edit, setEdit] = useState(null)
  return (
    <>
      <Head title="Personas" sub="Who asks this agent what. Each production question is attributed to a persona, and each eval-set question is tagged the same way, so you can see which kinds of users and questions the eval set covers." />
      <Guard res={r}>{(d) => (
        <>
          <div className="small muted" style={{ marginBottom: 8 }}>
            {num(d.prod_total)} production questions: {num(d.personas.reduce((s, p) => s + p.PROD_KNOWN, 0))} with a known persona (simulated or mapped user),
            the rest inferred from the question. {num(d.eval_total)} eval-set questions tagged.
          </div>
          <div className="pc-grid">
            {d.personas.map((p) => (
              <div key={p.PERSONA_ID} className="pc-card">
                <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
                  <b>{p.NAME}</b><button className="btn sm" onClick={() => setEdit(p)}>Edit</button></div>
                <div className="small muted" style={{ margin: '4px 0' }}>{short(p.DESCRIPTION, 180)}</div>
                {p.SUCCESS_SIGNAL && <div className="small"><span className="muted">Right means:</span> {p.SUCCESS_SIGNAL}</div>}
                {p.DATA_LITERACY && <div className="small"><span className="muted">Reads:</span> {LIT[p.DATA_LITERACY] || p.DATA_LITERACY}</div>}
                <div className="pc-nums small">
                  <span><b>{p.PROD_QUESTIONS}</b> asked{p.PROD_KNOWN ? ` (${p.PROD_KNOWN} known)` : ''}</span>
                  <span className={p.PROD_QUESTIONS && !p.EVAL_QUESTIONS ? 'bad-text' : ''}><b>{p.EVAL_QUESTIONS}</b> in eval set</span>
                </div>
                {(p.EXAMPLE_QUESTIONS || []).length > 0 && <div className="pc-ex">{p.EXAMPLE_QUESTIONS.slice(0, 3).map((x) => <div key={x} className="small quote">“{x}”</div>)}</div>}
                {(p.VOCABULARY || []).length > 0 && <div className="pc-vocab">{p.VOCABULARY.slice(0, 6).map((v) => <span key={v} className="chip">{v}</span>)}</div>}
              </div>))}
            <button className="pc-card pc-add" onClick={() => setEdit({})}>+ Add persona</button>
          </div>

          <Card title="What each persona asks" style={{ marginTop: 16 }}
            sub="Per cell: questions asked in production · questions in the eval set · judged correct on production (no expected answer needed). Red = asked but not in the eval set."
            right={<span className="seg">{[['type', 'question type'], ['topic', 'topic']].map(([k, l]) => <button key={k} className={axis === k ? 'on' : ''} onClick={() => { setAxis(k); setCell(null) }}>{l}</button>)}</span>}>
            <Guard res={m}>{(x) => <Matrix x={x} onPick={setCell} pick={cell} />}</Guard>
          </Card>
          {cell && <CellPanel cell={cell} axis={axis} names={m.data} onClose={() => setCell(null)} />}

          <div className="grid g2" style={{ marginTop: 16 }}>
            <UserMap d={d} onDone={() => { r.reload(); m.reload() }} />
            <Boundaries d={d} onDone={r.reload} />
          </div>
          {edit && <PersonaForm p={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); r.reload(); m.reload() }} />}
        </>)}</Guard>
    </>
  )
}

function Matrix({ x, onPick, pick }) {
  const by = Object.fromEntries(x.cells.map((c) => [`${c.persona}|${c.col}`, c]))
  const cols = x.cols.filter((c) => x.cells.some((k) => k.col === c.id && (k.prod || k.eval)))
  if (!cols.length) return <Empty>No questions attributed yet. Run the loop or simulate traffic.</Empty>
  return (
    <div style={{ overflowX: 'auto' }}>
      <table className="t plain small pm">
        <thead><tr><th />{cols.map((c) => <th key={c.id} title={c.id}>{c.name}</th>)}</tr></thead>
        <tbody>{x.rows.map((r) => (
          <tr key={r.id}><td className="pm-row">{r.name}</td>
            {cols.map((c) => {
              const k = by[`${r.id}|${c.id}`]
              if (!k) return <td key={c.id} className="pm-cell empty" />
              const gap = k.prod > 0 && k.eval === 0
              const on = pick && pick.persona === r.id && pick.col === c.id
              return (
                <td key={c.id} className={`pm-cell ${gap ? 'gap' : ''} ${on ? 'on' : ''}`} onClick={() => onPick({ persona: r.id, col: c.id })}
                  title={`${k.prod} asked in production · ${k.eval} in eval set v${x.eval_version ?? '–'} · ${k.judged ? `${k.judged_ok} of ${k.judged} judged correct` : 'not judged'}`}>
                  <div><b>{k.prod}</b> <span className="muted">asked</span></div>
                  <div><b>{k.eval}</b> <span className="muted">in eval</span></div>
                  {k.judged > 0 && <div className="muted">{k.judged_ok}/{k.judged} ok</div>}
                </td>)
            })}</tr>))}</tbody>
      </table>
      <div className="small muted" style={{ marginTop: 6 }}>{x.gaps} cells asked in production but not in eval set v{x.eval_version ?? '–'} · click a cell for its questions</div>
    </div>
  )
}

function CellPanel({ cell, axis, names, onClose }) {
  const r = useApi(`/personas/cell?persona=${encodeURIComponent(cell.persona)}&col=${encodeURIComponent(cell.col)}&axis=${axis}`)
  const [open, setOpen] = useState(null)
  const [jobId, setJobId] = useState(null)
  const [err, setErr] = useState(null)
  const job = useJob(jobId)
  const pname = names?.rows.find((x) => x.id === cell.persona)?.name || cell.persona
  const cname = names?.cols.find((x) => x.id === cell.col)?.name || cell.col
  const suggest = async (cid) => {
    setErr(null)
    try { setJobId((await api('/personas/suggest', { method: 'POST', body: { persona: cell.persona, concept_id: cid } })).job_id) } catch (e) { setErr(String(e)) }
  }
  return (
    <Card title={`${pname} · ${cname}`} style={{ marginTop: 16 }} right={<button className="btn" onClick={onClose}>Close</button>}>
      <Guard res={r}>{(d) => (
        <div className="grid g2">
          <div>
            <div className="jd-lbl">Asked in production ({d.prod.length})</div>
            {d.prod.length ? d.prod.map((q) => (
              <div key={q.REQUEST_ID} className="pm-q">
                <button className="linkish" onClick={() => setOpen(q.REQUEST_ID)}>{short(q.QUESTION, 160)}</button>
                <div className="small muted">{methodLabel(q.METHOD)} persona · {q.OK == null ? 'not judged' : q.OK ? <span className="ok-text">judged correct</span> : <span className="bad-text">judged not correct</span>}</div>
              </div>)) : <Empty>None.</Empty>}
            {d.concepts.length > 0 && <>
              <div className="jd-lbl">Add an eval question in this persona's voice</div>
              <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{d.concepts.map((c) => (
                <button key={c.CONCEPT_ID} className="btn sm" disabled={job?.status === 'RUNNING'} onClick={() => suggest(c.CONCEPT_ID)}
                  title={`Writes one question about ${c.NAME} from this persona's production questions; it appears in Configure Evaluation`}>{c.NAME} <span className="muted">({c.N})</span></button>))}</div>
              {job?.status === 'RUNNING' && <div className="small muted" style={{ marginTop: 4 }}>Writing a question…</div>}
              {job?.status === 'DONE' && <div className="small" style={{ marginTop: 4 }}>Done. Review it in <a href="#review">Configure Evaluation</a>.</div>}
              {job?.status === 'FAILED' && <div className="small bad-text">{job.error}</div>}
              {err && <div className="small bad-text">{err}</div>}
            </>}
          </div>
          <div>
            <div className="jd-lbl">In eval set v{d.eval_version ?? '–'} ({d.evals.length})</div>
            {d.evals.length ? d.evals.map((q) => (
              <div key={q.QUESTION_ID} className="pm-q"><div className="small">{short(q.QUESTION, 200)}</div>
                <div className="small muted">{q.PROD ? <>on {d.prod_alias}: {q.PROD.correct ? <span className="ok-text">correct</span> : <span className="bad-text">not correct</span>}</> : `not run on ${d.prod_alias} yet`}</div></div>))
              : <Empty>No eval question for this persona and {axis === 'topic' ? 'topic' : 'question type'} yet.</Empty>}
          </div>
        </div>)}</Guard>
      {open && <TraceDrawer id={open} onClose={() => setOpen(null)} />}
    </Card>
  )
}

function UserMap({ d, onDone }) {
  const [err, setErr] = useState(null)
  const [picked, setPicked] = useState({})   // user -> persona chosen, shown before the server answers
  const mapped = { ...Object.fromEntries(d.user_map.map((u) => [u.USER_NAME, u.PERSONA_ID])), ...picked }
  const save = async (user, pid) => {
    setErr(null); setPicked((p) => ({ ...p, [user]: pid }))
    try { await api('/personas/user-map', { method: 'POST', body: { user_name: user, persona_id: pid || null } }); onDone() }
    catch (e) { setErr(String(e)); setPicked((p) => { const n = { ...p }; delete n[user]; return n }) }
  }
  return (
    <Card title="Who is who" sub="Map Snowflake users to a persona. A mapping beats inference: that user's questions count as known.">
      {d.users.length ? (
        <table className="t plain small">
          <thead><tr><th>User</th><th>Questions</th><th>Persona</th></tr></thead>
          <tbody>{d.users.map((u) => (
            <tr key={u.USER_NAME}><td>{u.USER_NAME}</td><td>{u.N}</td>
              <td><select value={mapped[u.USER_NAME] || ''} onChange={(e) => save(u.USER_NAME, e.target.value)}>
                <option value="">infer from each question</option>{d.personas.map((p) => <option key={p.PERSONA_ID} value={p.PERSONA_ID}>{p.NAME}</option>)}</select></td></tr>))}</tbody>
        </table>) : <Empty>No production users yet.</Empty>}
      {err && <div className="small bad-text">{err}</div>}
    </Card>
  )
}

function Boundaries({ d: d0, onDone }) {
  const [over, setOver] = useState({})       // `${kind}:${id}` -> decision, shown before the server answers
  const [err, setErr] = useState(null)
  const d = { ...d0, rules: d0.rules.filter((x) => over[`rules:${x.RULE_ID}`] !== 'rejected').map((x) => ({ ...x, STATUS: over[`rules:${x.RULE_ID}`] || x.STATUS })),
    out_of_scope: d0.out_of_scope.filter((x) => over[`out_of_scope:${x.OOS_ID}`] !== 'rejected').map((x) => ({ ...x, STATUS: over[`out_of_scope:${x.OOS_ID}`] || x.STATUS })) }
  const act = async (kind, id, decision) => {
    if (decision === 'rejected' && !window.confirm('Remove this? Judges and the simulator stop using it.')) return
    setErr(null); setOver((o) => ({ ...o, [`${kind}:${id}`]: decision }))
    try { await api(`/context/${kind}/${encodeURIComponent(id)}`, { method: 'POST', body: { decision } }) }
    catch (e) { setErr(String(e)); setOver((o) => { const n = { ...o }; delete n[`${kind}:${id}`]; return n }) }
    onDone()
  }
  const Row = ({ kind, id, name, text, status }) => (
    <div className="pm-q"><div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap', gap: 8 }}>
      <div><b className="small">{name}</b> <span className="small muted">{status === 'drafted' ? '· drafted' : ''}</span><div className="small muted">{short(text, 220)}</div></div>
      <span className="row" style={{ gap: 4, flexWrap: 'nowrap' }}>
        {status !== 'confirmed' && <button className="btn sm" onClick={() => act(kind, id, 'confirmed')}>Confirm</button>}
        <button className="btn sm" onClick={() => act(kind, id, 'rejected')}>Remove</button></span></div></div>)
  return (
    <Card title="Boundaries" sub="Business rules and out-of-scope topics the judges and the simulator use. Drafted from the agent; confirm or remove.">
      {err && <div className="small bad-text">{err}</div>}
      <div className="jd-lbl" style={{ marginTop: 0 }}>Business rules ({d.rules.length})</div>
      {d.rules.map((x) => <Row key={x.RULE_ID} kind="rules" id={x.RULE_ID} name={x.NAME} text={x.RULE_TEXT} status={x.STATUS} />)}
      <div className="jd-lbl">Out of scope ({d.out_of_scope.length})</div>
      {d.out_of_scope.map((x) => <Row key={x.OOS_ID} kind="out_of_scope" id={x.OOS_ID} name={x.NAME} text={`${x.DESCRIPTION || ''}${x.EXPECTED_BEHAVIOR ? ` → ${x.EXPECTED_BEHAVIOR}` : ''}`} status={x.STATUS} />)}
    </Card>
  )
}

function PersonaForm({ p, onClose, onSaved }) {
  const [f, setF] = useState({ persona_id: p.PERSONA_ID, name: p.NAME || '', description: p.DESCRIPTION || '', goals: (p.GOALS || []).join('\n'),
    vocabulary: (p.VOCABULARY || []).join(', '), example_questions: (p.EXAMPLE_QUESTIONS || []).join('\n'), weight: p.WEIGHT ?? 1, success_signal: p.SUCCESS_SIGNAL || '', data_literacy: p.DATA_LITERACY || '',
    stakes: p.STAKES || '', data_scope: p.DATA_SCOPE || '' })
  const [err, setErr] = useState(null)
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value })
  const save = async () => {
    setErr(null)
    try {
      await api('/personas', { method: 'POST', body: { ...f, weight: Number(f.weight) || 1, goals: f.goals.split('\n').map((x) => x.trim()).filter(Boolean),
        vocabulary: f.vocabulary.split(',').map((x) => x.trim()).filter(Boolean),
        example_questions: f.example_questions.split('\n').map((x) => x.trim()).filter(Boolean), data_literacy: f.data_literacy || null } })
      onSaved()
    } catch (e) { setErr(String(e)) }
  }
  return (
    <div className="overlay" onClick={onClose}><div className="drawer" onClick={(e) => e.stopPropagation()} style={{ width: 560 }}>
      <h3>{p.PERSONA_ID ? `Edit ${p.NAME}` : 'New persona'}</h3>
      <div className="jd-form">
        <label>Name<input value={f.name} onChange={set('name')} /></label>
        <label>Who they are<textarea rows={3} value={f.description} onChange={set('description')} /></label>
        <label>What a right answer means to them (success signal)<textarea rows={2} value={f.success_signal} onChange={set('success_signal')} /></label>
        <label>How they read answers<select value={f.data_literacy} onChange={set('data_literacy')}>
          <option value="">not set</option>{Object.entries(LIT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label>Cost of a wrong answer<input value={f.stakes} onChange={set('stakes')} /></label>
        <label>Data they may see<input value={f.data_scope} onChange={set('data_scope')} /></label>
        <label>Goals (one per line)<textarea rows={3} value={f.goals} onChange={set('goals')} /></label>
        <label>Their words (comma separated)<input value={f.vocabulary} onChange={set('vocabulary')} /></label>
        <label>Example questions (one per line, as they would type them)<textarea rows={4} value={f.example_questions} onChange={set('example_questions')}
          placeholder={'which bonds mature next quarter?\nhow many active swaps do we have with JPM'} />
          <span className="small muted">Simulated traffic and drafted eval questions copy this style; persona inference uses it to tell personas apart.</span></label>
        <label>Share of simulated traffic (weight)<input type="number" step="0.1" min="0" value={f.weight} onChange={set('weight')} /></label>
      </div>
      <div className="row" style={{ gap: 8, marginTop: 10 }}>
        <button className="btn primary" disabled={!f.name.trim()} onClick={save}>Save</button><button className="btn" onClick={onClose}>Cancel</button></div>
      {err && <div className="small bad-text">{err}</div>}
    </div></div>
  )
}
