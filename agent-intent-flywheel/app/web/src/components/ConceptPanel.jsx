import { useEffect, useState } from 'react'
import { api, fmtTs, num, short, useApi, useJob } from '../api'
import { TraceDrawer } from '../pages/Traces'
import { Empty, ErrorBox, Loading } from './ui'

const TYPE_LABEL = { SEMANTIC_VIEW: 'semantic view', VERIFIED_QUERY: 'verified query', ONTOLOGY_TERM: 'ontology term', SENSE: 'context lookup' }
const typeLabel = (x) => (x.ASSET_TYPE === 'SV_MEMBER' ? (x.ASSET_KIND || 'member').toLowerCase() : TYPE_LABEL[x.ASSET_TYPE] || x.ASSET_TYPE?.toLowerCase())
const shortName = (x) => (x.ASSET_TYPE === 'SV_MEMBER' ? String(x.ASSET_NAME).split('.').slice(-1)[0] : x.ASSET_NAME)

// The two numbers used everywhere. Both are "x of y"; red when under 60%.
// EvalResult: eval runs graded against the expected answer (answer correctness >= threshold).
// JudgeResult: production questions graded by the reference-free correctness judge (no expected answer).
export function EvalResult({ passed, scored, empty = 'no eval runs', noun = 'eval runs correct' }) {
  if (!scored) return <span className="muted">{empty}</span>
  const bad = passed / scored < 0.6
  return <span style={{ color: bad ? 'var(--coral)' : undefined, fontWeight: 600 }}>{passed} of {scored} {noun}</span>
}
export const JudgeResult = (p) => <EvalResult empty="not judged yet" noun="judged correct" {...p} />

// Reference-free judge checks on one production answer, scored 0-1 in quarter steps.
export const JUDGE_LABEL = { answer_correctness_rf: 'correct', tool_selection_rf: 'right tool', tool_execution_rf: 'right inputs',
  groundedness: 'grounded', business_rules_rf: 'business rules', scope_refusal: 'scope' }
export function JudgeScores({ scores, labels }) {
  const sc = typeof scores === 'string' ? (() => { try { return JSON.parse(scores) } catch { return null } })() : scores
  if (!sc || !Object.keys(sc).length) return <span className="small muted">not judged yet</span>
  const keys = [...Object.keys(JUDGE_LABEL).filter((k) => k in sc), ...Object.keys(sc).filter((k) => !(k in JUDGE_LABEL))]
  return <span className="judge-row">{keys.filter((k) => sc[k] != null).map((k) => {
    const v = Number(sc[k])
    const label = labels?.[k] || JUDGE_LABEL[k] || k.replace(/_rf$/, '').replace(/_/g, ' ')
    return <span key={k} className={`judge ${v < 0.5 ? 'bad' : v < 0.9 ? 'mid' : 'ok'}`} title={`${label}: ${v.toFixed(2)} (reference-free judge, 0 / 0.33 / 0.67 / 1)`}>{label} {v.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')}</span>
  })}</span>
}

export const Mark = ({ v, thr }) => (v == null ? <span className="muted">–</span>
  : v >= thr ? <span title={`answer correctness ${Number(v).toFixed(2)}`} style={{ color: 'var(--teal)', fontWeight: 700 }}>✓</span>
    : <span title={`answer correctness ${Number(v).toFixed(2)}`} style={{ color: 'var(--coral)', fontWeight: 700 }}>✗</span>)

const Frac = ({ passed, scored }) => (!scored ? <span className="muted">–</span>
  : <span style={{ color: passed / scored < 0.6 ? 'var(--coral)' : undefined, fontWeight: 600 }}>{passed} of {scored}</span>)

// How much of production asks about this concept vs how much of the eval set tests it.
const COV = { UNCOVERED: ['Not tested', 'bad'], UNDER: ['Under-tested', 'warn'], OK: ['Covered', 'ok'], EVAL_ONLY: ['Tested, not asked', 'mid'] }
function Coverage({ cov, evalQ }) {
  if (!cov) return null
  const [label, tone] = COV[cov.COVERAGE_STATUS] || [cov.COVERAGE_STATUS, 'mid']
  const ps = cov.PROD_SHARE || 0
  const es = evalQ?.current?.questions ? (evalQ.questions || 0) / evalQ.current.questions : cov.EVAL_SHARE || 0
  const row = (k, n, sh) => (
    <div className="cov-row"><span className="cov-k">{k}</span><span className="cov-bar" title="0% to 100%"><span style={{ width: `${Math.min(100, 100 * sh)}%`, minWidth: sh > 0 ? 3 : 0 }} /></span>
      <span className="cov-n">{n} · {(100 * sh).toFixed(1)}%</span></div>)
  return (
    <div className="cov">
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
        <span className="small"><b>Coverage</b><span className="muted"> · share of production questions vs share of the eval set</span></span>
        <span className={`cov-pill ${tone}`}>{label}</span>
      </div>
      {row('Production', `${num(cov.PROD_TRACES || 0)} asked`, ps)}
      {row('Eval set', `${num(evalQ?.questions || 0)} of ${num(evalQ?.current?.questions || 0)}`, es)}
    </div>
  )
}

function Section({ title, hint, children }) {
  return (
    <div className="c360-sec">
      <h3>{title}</h3>
      {hint && <div className="small muted" style={{ margin: '-2px 0 6px' }}>{hint}</div>}
      {children}
    </div>
  )
}

// One business concept, in plain language: what it means -> what answered it -> what users asked -> evals -> suggestions.
export default function ConceptPanel({ id, onSelectAsset }) {
  const [traceId, setTraceId] = useState(null)
  const [allTraces, setAllTraces] = useState(false)
  const [failsOnly, setFailsOnly] = useState(false)
  const r = useApi(`/concepts/${encodeURIComponent(id)}/360`, [id])
  const [jobId, setJobId] = useState(null)
  const job = useJob(jobId)
  const [busy, setBusy] = useState(null)
  useEffect(() => {
    if (job && job.status !== 'RUNNING') { setJobId(null); r.reload() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status])
  if (r.loading && !r.data) return <Loading />
  if (r.error) return <ErrorBox error={r.error} />
  const d = r.data
  const c = d.concept || {}
  const thr = d.pass_threshold ?? 0.6
  const prod = d.versions === 'prod'
  const answered = (d.answered_in_practice || []).filter((x) => ['SEMANTIC_VIEW', 'VERIFIED_QUERY', 'ONTOLOGY_TERM', 'SENSE'].includes(x.ASSET_TYPE)
    || (x.ASSET_TYPE === 'SV_MEMBER' && x.ASSET_KIND === 'METRIC'))
  const generate = async () => { const j = await api('/suggestions/generate', { method: 'POST', body: { n: 1, concept_id: id } }); setJobId(j.job_id) }
  const decide = async (sid, what) => {
    const st = { dismiss: 'dismissed', reject: 'rejected' }[what]   // accept builds a new eval-set version: keep its busy state
    if (st) r.patch((d) => JSON.parse(JSON.stringify(d), (k, v) => (v && typeof v === 'object' && v.SUGGESTION_ID === sid ? { ...v, STATUS: st } : v)))
    setBusy(sid)
    try { await api(`/suggestions/${sid}/${what}`, { method: 'POST', body: {} }) } finally { setBusy(null); r.reload() }
  }
  const aliases = (d.eval_questions?.by_alias || []).map((x) => x.alias)  // versions with a complete run of the eval set
  return (
    <div className="c360">
      <h2 style={{ fontSize: 19 }}>{c.NAME}</h2>
      <p style={{ lineHeight: 1.5, margin: '6px 0' }}>{c.DESCRIPTION}</p>
      {(c.SYNONYMS || []).length > 0 && <div className="small muted">Users also say: {(c.SYNONYMS || []).slice(0, 6).join(' · ')}</div>}
      <Section title="How this concept performs">
        <div className="perf">
          <div className="perf-box" title={`Graded against the expected answer, score ≥ ${thr}, latest complete run of eval set v${d.eval_questions?.current?.version}`}>
            <div className="perf-k">Eval set · {d.prod_alias}</div>
            {!d.eval_questions?.questions ? <div className="perf-v muted">No eval questions</div>
              : d.prod_written?.scored ? <div className="perf-v"><Frac passed={d.prod_written.passed} scored={d.prod_written.scored} /> <span className="perf-u">correct</span></div>
                : <div className="perf-v muted">Not run yet</div>}
            <div className="small muted">vs the expected answer</div>
          </div>
          <div className="perf-box" title={`Reference-free correctness judge, no expected answer, score ≥ ${thr}`}>
            <div className="perf-k">Production</div>
            {d.judged_by_source?.asked?.scored ? <div className="perf-v"><Frac {...d.judged_by_source.asked} /> <span className="perf-u">judged correct</span></div>
              : <div className="perf-v muted">Not judged yet</div>}
            <div className="small muted">by the correctness judge</div>
          </div>
        </div>
        <Coverage cov={d.coverage} evalQ={d.eval_questions} />
        {(d.eval_questions?.by_alias || []).length > 1 && d.eval_questions.questions > 0 && (
          <table className="t plain small" style={{ marginTop: 8 }}>
            <thead><tr><th>Agent version</th><th>Eval questions correct</th></tr></thead>
            <tbody>{d.eval_questions.by_alias.map((x) => (
              <tr key={x.alias} style={x.alias === d.prod_alias ? { fontWeight: 600 } : undefined}>
                <td>{x.alias}{x.alias === d.prod_alias ? ' (production)' : ''}{x.stale && <span className="bad-text"> · ran v{x.dataset_version}</span>}</td>
                <td><Frac passed={x.correct} scored={x.questions} /></td></tr>))}</tbody>
          </table>)}
      </Section>
      <Section title="Where this concept comes from" hint="A trace or eval answer is linked to a concept in two ways: the question asked about it, or the agent used its governed definition to answer.">
        <table className="t plain small">
          <thead><tr><th>Linked because…</th><th>Production questions</th><th>Judged correct</th></tr></thead>
          <tbody>
            <tr><td><b>Asked in the question</b><div className="muted">resolved from the question text</div></td>
              <td>{num((d.traces_by_source?.asked_only || 0) + (d.traces_by_source?.both || 0))}</td>
              <td><Frac {...d.judged_by_source?.asked} /></td></tr>
            <tr><td><b>Used to answer</b><div className="muted">tool calls touched its governed definition</div></td>
              <td>{num((d.traces_by_source?.used_only || 0) + (d.traces_by_source?.both || 0))}</td>
              <td><Frac {...d.judged_by_source?.used} /></td></tr>
            <tr><td><b>Both</b></td><td>{num(d.traces_by_source?.both || 0)}</td>
              <td><Frac {...d.judged_by_source?.both} /></td></tr>
          </tbody>
        </table>
        {(d.traces_by_source?.used_only || 0) > 0 && <div className="small muted" style={{ marginTop: 6 }}>{num(d.traces_by_source.used_only)} production answers used this concept's definition without the question asking for it (e.g. a filter or join).</div>}
        {(d.traces_by_source?.asked_only || 0) > 0 && <div className="small muted">{num(d.traces_by_source.asked_only)} production questions asked about it but the answer never touched its governed definition.</div>}
        <div className="small" style={{ marginTop: 6 }}><span className="muted">Governed definitions that count as “used”: </span>
          {(d.governed_definitions || []).length ? d.governed_definitions.map((g) => (
            <span key={g.ASSET_ID} className="chip click" onClick={() => onSelectAsset?.(g.ASSET_ID)} title={g.METHOD}>{g.ASSET_TYPE === 'ONTOLOGY_TERM' ? 'Business Ontology: ' : ''}{g.ASSET_NAME || g.ASSET_ID}</span>))
            : <span className="muted">none seen in traces (no Business Ontology term or bound semantic-view member was accessed)</span>}</div>
      </Section>

      <Section title="Answered by" hint="Data the agent's tool calls actually used for this concept.">
        {answered.length ? answered.slice(0, 8).map((x) => (
          <div key={x.ASSET_ID} className="line" onClick={onSelectAsset ? () => onSelectAsset(x.ASSET_ID) : undefined} style={{ cursor: onSelectAsset ? 'pointer' : undefined }}>
            <div><b>{shortName(x)}</b> <span className="muted small">{typeLabel(x)}</span></div>
            <div className="small muted">used for {num(x.N_PROD || 0)} production question{x.N_PROD === 1 ? '' : 's'} about {c.NAME}</div>
          </div>)) : <Empty>No tool calls recorded for this concept yet.</Empty>}
      </Section>

      {d.who_asks?.length > 0 && (
        <Section title="Who asks" hint="Production questions about this concept by persona: known = simulated or a mapped user, otherwise inferred from the question.">
          <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{d.who_asks.map((w) => (
            <span key={w.PERSONA_ID} className="chip">{w.NAME || 'Unknown'} <b>{w.N}</b>{w.KNOWN ? <span className="muted"> · {w.KNOWN} known</span> : ''}</span>))}</div>
        </Section>)}

      <Section title="Questions users asked" hint={`Production traffic${prod ? ` on ${d.prod_alias}` : ''}, newest first. Each answer is scored by reference-free judges (0-1, no expected answer); red = below 0.5.`}>
        {d.traces?.length ? d.traces.slice(0, allTraces ? 50 : 5).map((t) => (
          <div key={t.REQUEST_ID} className="line click" title="Open the full trace" onClick={() => setTraceId(t.REQUEST_ID)}>
            <div>“{short(t.QUESTION, 160)}” <span className="muted small">open trace →</span></div>
            <div className="small muted">{fmtTs(t.START_TS)}{!prod && ` · ${t.ALIAS}`}{t.FEEDBACK_POSITIVE === false && ' · user gave thumbs-down'}{t.IS_REPHRASED && ' · user rephrased it'}</div>
            <div style={{ marginTop: 3 }}><JudgeScores scores={t.SCORES} labels={d.judge_labels} /></div>
          </div>)) : <Empty>No production questions yet.</Empty>}
        {d.traces?.length > 5 && <button className="btn" style={{ marginTop: 6 }} onClick={() => setAllTraces(!allTraces)}>{allTraces ? 'Show fewer' : `Show all ${d.traces.length}`}</button>}
      </Section>

      <Section title={`Eval set v${d.eval_questions?.current?.version ?? ''} questions about ${c.NAME}`} hint={`One chip per agent version that ran the eval set: ✓ = correct against the expected answer (score ≥ ${thr}), ✗ = incorrect.`}>
        {d.evals?.length ? (<>
          <div className="row small muted" style={{ gap: 10, marginBottom: 6 }}>
            <span>{d.evals.length} question{d.evals.length === 1 ? '' : 's'} · {aliases.length} version{aliases.length === 1 ? '' : 's'}</span>
            {aliases.length > 1 && <label><input type="checkbox" checked={failsOnly} onChange={(e) => setFailsOnly(e.target.checked)} /> only questions that failed somewhere</label>}
          </div>
          {d.evals.filter((e) => !failsOnly || Object.values(e.BY_ALIAS || {}).some((v) => v != null && v < thr)).map((e) => {
            const by = e.BY_ALIAS || {}
            const ran = aliases.filter((al) => by[al] != null)
            const passed = ran.filter((al) => by[al] >= thr).length
            return (
              <div key={e.ROW_ID} className="evq">
                <div className="evq-q">{short(e.INPUT_QUERY, 220)}</div>
                <div className="evq-runs">
                  {ran.length ? <span className="small" style={{ fontWeight: 600, color: passed / ran.length < 0.6 ? 'var(--coral)' : undefined, marginRight: 4 }}>{passed}/{ran.length}</span>
                    : <span className="small muted">not run</span>}
                  {aliases.map((al) => {
                    const v = by[al]
                    return <span key={al} className={`evq-run ${v == null ? 'none' : v >= thr ? 'ok' : 'bad'}`}
                      title={`${al}: ${v == null ? 'not run on this version' : `answer correctness ${Number(v).toFixed(2)}`}`}>
                      {al.replace(/^VERSION\$/, 'v')}{v == null ? '' : v >= thr ? ' ✓' : ' ✗'}</span>
                  })}
                </div>
              </div>)
          })}
        </>        ) : <div className="note-box">No question in eval set v{d.eval_questions?.current?.version} is about {c.NAME}{d.coverage?.PROD_TRACES ? `, but users asked about it ${d.coverage.PROD_TRACES} times` : ''}. Add one from the suggestions below.</div>}
      </Section>

      <Section title="Suggested eval questions" hint="Written from the questions above; the expected answer comes from running the governed SQL.">
        {(d.suggestions || []).filter((s) => s.STATUS !== 'dismissed').map((s) => (
          <div key={s.SUGGESTION_ID} className="sugg">
            <b>{s.QUESTION}</b>
            <div className="small" style={{ marginTop: 4 }}>Expected: {short(s.DRAFT?.ground_truth?.ground_truth_output || s.DRAFT?.error, 220)}</div>
            {s.STATUS === 'suggested' ? <div className="row" style={{ marginTop: 6 }}>
              <button className="btn primary" disabled={busy === s.SUGGESTION_ID} onClick={() => decide(s.SUGGESTION_ID, 'accept')}>{busy === s.SUGGESTION_ID ? 'Adding…' : `Add to eval set (creates v${(d.eval_questions?.current?.version || 0) + 1})`}</button>
              <button className="btn" disabled={busy === s.SUGGESTION_ID} onClick={() => decide(s.SUGGESTION_ID, 'dismiss')}>Dismiss</button>
            </div> : <div className="small muted" style={{ marginTop: 4 }}>{s.STATUS === 'accepted' ? `Added in eval set v${s.DATASET_VERSION}` : s.STATUS}</div>}
          </div>))}
        <button className="btn" style={{ marginTop: 8 }} disabled={job?.status === 'RUNNING'} onClick={generate}>{job?.status === 'RUNNING' ? 'Writing a question…' : '+ Suggest a question'}</button>
      </Section>
      {traceId && <TraceDrawer id={traceId} onClose={() => setTraceId(null)} />}
    </div>
  )
}
